"""AccountManager: virtual sub-accounts over one broker account.

Every state change is first appended to the audit log, then applied from the record that was written.
restore() replays the same records through the same _apply(), so the state after a restart is the
state the log describes, with no second code path to drift.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, fields
from datetime import date, datetime
from decimal import Decimal
from typing import Callable
from zoneinfo import ZoneInfo

from .audit import AuditLog, HaltSwitch
from .broker import Broker, BrokerOrder, StatusUpdate
from .limits import BotLimits, check_order
from .models import (
    BOT_ID_RE,
    ZERO,
    Fill,
    Order,
    OrderRejected,
    OrderRequest,
    OrderStatus,
    OrderType,
    Position,
    Side,
    SubAccount,
    TimeInForce,
)

NY = ZoneInfo("America/New_York")
Clock = Callable[[], datetime]
PriceSource = Callable[[str], Decimal]


class AccountManager:
    def __init__(
        self,
        broker: Broker,
        audit: AuditLog,
        halt: HaltSwitch,
        price: PriceSource,
        clock: Clock,
    ):
        self.broker = broker
        self.audit = audit
        self.halt = halt
        self.price = price
        self.clock = clock
        self._lock = threading.RLock()
        self._subs: dict[str, SubAccount] = {}
        self._limits: dict[str, BotLimits] = {}
        self._orders: dict[str, Order] = {}
        self._fills: dict[str, list[Fill]] = {}
        self._exec_ids: set[str] = set()
        self._halted_symbols: dict[str, str] = {}
        self._seq = 0
        broker.connect(self._on_fill, self._on_status)

    # --- setup ---------------------------------------------------------------------------------
    def restore(self) -> int:
        """Rebuild state from the audit log. Call once, before any other method. Returns records read."""
        with self._lock:
            if self._subs or self._orders:
                raise RuntimeError("restore() must run on an empty manager")
            n = 0
            for rec in self.audit.read():
                self._apply(rec)
                n += 1
            return n

    def add_bot(self, bot_id: str, capital: Decimal, limits: BotLimits, currency: str = "USD") -> None:
        if not BOT_ID_RE.match(bot_id):
            raise ValueError(f"bad bot id {bot_id!r}: lowercase letters, digits and _ only")
        with self._lock:
            if bot_id in self._subs:
                raise ValueError(f"bot {bot_id} already has a sub-account")
            self._write("allocate", bot_id=bot_id, currency=currency, capital=Decimal(capital))
            self.set_limits(bot_id, limits)

    def set_limits(self, bot_id: str, limits: BotLimits) -> None:
        with self._lock:
            self._sub(bot_id)
            self._write("limits", bot_id=bot_id, limits=asdict(limits))

    def account(self, bot_id: str) -> "Account":
        with self._lock:
            self._sub(bot_id)
        return Account(self, bot_id)

    # --- orders (northbound, called through Account) -------------------------------------------
    def submit(self, bot_id: str, req: OrderRequest) -> str:
        with self._lock:
            sub = self._sub(bot_id)
            reasons: list[str] = []
            if self.halt.active():
                reasons.append("HALT switch is on")
            if req.symbol in self._halted_symbols:
                reasons.append(f"{req.symbol} is halted: {self._halted_symbols[req.symbol]}")
            if not reasons:
                try:
                    reasons = check_order(
                        sub,
                        self._limits[bot_id],
                        self._open_orders(bot_id),
                        req,
                        self.price,
                        self._orders_today(bot_id),
                        self.broker.is_shortable,
                    )
                except Exception as e:  # no price, broker lookup failed: refuse, never guess
                    reasons = [f"pre-trade check failed: {type(e).__name__}: {e}"]
            if reasons:
                self._write("rejected", bot_id=bot_id, request=asdict(req), reasons=reasons)
                raise OrderRejected(reasons)

            order_id = f"{bot_id}-{self._seq + 1:06d}"
            self._write("accepted", bot_id=bot_id, order_id=order_id, request=asdict(req))
            try:
                self.broker.submit(
                    BrokerOrder(
                        client_order_id=order_id,
                        symbol=req.symbol,
                        side=req.side,
                        quantity=req.quantity,
                        order_type=req.order_type,
                        limit_price=req.limit_price,
                        tif=req.tif,
                        currency=req.currency,
                    )
                )
            except Exception as e:
                self._write("status", order_id=order_id, status=OrderStatus.REJECTED,
                            reason=f"broker submit failed: {type(e).__name__}: {e}")
                raise OrderRejected([f"broker submit failed: {e}"]) from e
            return order_id

    def cancel(self, bot_id: str, order_id: str) -> None:
        with self._lock:
            o = self._orders.get(order_id)
            if o is None or o.bot_id != bot_id:
                raise KeyError(f"{order_id} is not an order of bot {bot_id}")
            if not o.status.is_open:
                return
            self._write("cancel_request", bot_id=bot_id, order_id=order_id)
            self.broker.cancel(order_id)

    # --- broker callbacks (southbound) ---------------------------------------------------------
    def _on_fill(self, fill: Fill) -> None:
        with self._lock:
            if fill.exec_id in self._exec_ids:
                return  # brokers resend executions after a reconnect
            o = self._orders.get(fill.order_id)
            if o is None:
                self._write("unattributed_fill", fill=asdict(fill))
                self._write("symbol_halt", symbol=fill.symbol,
                            reason=f"fill {fill.exec_id} for unknown order {fill.order_id}")
                return
            if fill.symbol != o.request.symbol or fill.side != o.request.side:
                self._write("symbol_halt", symbol=fill.symbol,
                            reason=f"fill {fill.exec_id} does not match order {o.order_id}")
            elif fill.quantity > o.request.quantity - o.filled_quantity:
                self._write("symbol_halt", symbol=fill.symbol,
                            reason=f"overfill on {o.order_id} by {fill.exec_id}")
            # A real execution is always booked, even when it also halts the symbol.
            self._write("fill", bot_id=o.bot_id, fill=asdict(fill))

    def _on_status(self, upd: StatusUpdate) -> None:
        with self._lock:
            o = self._orders.get(upd.client_order_id)
            if o is None or not o.status.is_open:
                self._write("status_ignored", order_id=upd.client_order_id, status=upd.status,
                            reason=upd.reason)
                return
            self._write("status", order_id=upd.client_order_id, status=upd.status, reason=upd.reason)

    # --- account-wide operations ---------------------------------------------------------------
    def reconcile(self) -> dict[str, tuple[Decimal, Decimal]]:
        """Compare the sum of bot positions with the broker's. Halts every mismatched symbol.

        Returns {symbol: (ledger_total, broker_total)} for mismatches. Run it after fills settle and on
        a timer; live position reports lag fills, so it is not run inside every fill callback.
        """
        with self._lock:
            ledger: dict[str, Decimal] = {}
            for sub in self._subs.values():
                for s, p in sub.positions.items():
                    ledger[s] = ledger.get(s, ZERO) + p.quantity
            broker = self.broker.positions()
            bad = {
                s: (ledger.get(s, ZERO), broker.get(s, ZERO))
                for s in set(ledger) | set(broker)
                if ledger.get(s, ZERO) != broker.get(s, ZERO)
            }
            self._write("reconcile", mismatches={s: [str(a), str(b)] for s, (a, b) in bad.items()})
            for s, (a, b) in sorted(bad.items()):
                if s not in self._halted_symbols:
                    self._write("symbol_halt", symbol=s, reason=f"reconcile: ledger {a} vs broker {b}")
            return bad

    def clear_symbol(self, symbol: str, reason: str) -> None:
        """Manual: lift a symbol halt after the cause is understood."""
        with self._lock:
            if symbol in self._halted_symbols:
                self._write("symbol_clear", symbol=symbol, reason=reason)

    def halted_symbols(self) -> dict[str, str]:
        with self._lock:
            return dict(self._halted_symbols)

    def accrue_borrow(self, annual_rate: Callable[[str], Decimal]) -> None:
        """Charge one day of borrow fee on every short (rate * notional / 360). Call once per day."""
        with self._lock:
            for sub in self._subs.values():
                for s, p in list(sub.positions.items()):
                    if p.quantity < 0:
                        fee = (-p.quantity * self.price(s) * annual_rate(s) / 360).quantize(Decimal("0.0001"))
                        if fee > 0:
                            self._write("borrow_fee", bot_id=sub.bot_id, symbol=s, amount=fee)

    # --- reads ---------------------------------------------------------------------------------
    def snapshot(self, bot_id: str) -> SubAccount:
        with self._lock:
            sub = self._sub(bot_id)
            return SubAccount(
                bot_id=sub.bot_id, currency=sub.currency, cash=sub.cash, allocated=sub.allocated,
                positions={s: Position(**asdict(p)) for s, p in sub.positions.items()},
                commissions=sub.commissions, borrow_fees=sub.borrow_fees, realized_pnl=sub.realized_pnl,
            )

    def orders(self, bot_id: str) -> list[Order]:
        with self._lock:
            return [o for o in self._orders.values() if o.bot_id == bot_id]

    def fills(self, bot_id: str, since: datetime | None = None) -> list[Fill]:
        with self._lock:
            return [f for f in self._fills.get(bot_id, []) if since is None or f.ts >= since]

    # --- internals -----------------------------------------------------------------------------
    def _write(self, kind: str, **data) -> None:
        rec = self.audit.append(kind, self.clock(), **data)
        self._apply(rec)

    def _apply(self, rec: dict) -> None:
        k = rec["kind"]
        ts = datetime.fromisoformat(rec["ts"])
        if k == "allocate":
            cap = Decimal(rec["capital"])
            self._subs[rec["bot_id"]] = SubAccount(rec["bot_id"], rec["currency"], cash=cap, allocated=cap)
            self._fills[rec["bot_id"]] = []
        elif k == "limits":
            self._limits[rec["bot_id"]] = _limits_from_dict(rec["limits"])
        elif k == "accepted":
            self._seq += 1
            self._orders[rec["order_id"]] = Order(
                rec["order_id"], rec["bot_id"], _request_from_dict(rec["request"]), created_ts=ts
            )
        elif k == "fill":
            f = _fill_from_dict(rec["fill"])
            self._exec_ids.add(f.exec_id)
            o = self._orders[f.order_id]
            o.filled_quantity += f.quantity
            if o.status.is_open:
                o.status = OrderStatus.FILLED if o.filled_quantity >= o.request.quantity else OrderStatus.PARTIAL
            self._subs[rec["bot_id"]].apply_fill(f)
            self._fills[rec["bot_id"]].append(f)
        elif k == "status":
            o = self._orders[rec["order_id"]]
            o.status = OrderStatus(rec["status"])
            o.reason = rec.get("reason")
        elif k == "unattributed_fill":
            self._exec_ids.add(rec["fill"]["exec_id"])
        elif k == "borrow_fee":
            sub = self._subs[rec["bot_id"]]
            amt = Decimal(rec["amount"])
            sub.cash -= amt
            sub.borrow_fees += amt
        elif k == "symbol_halt":
            self._halted_symbols[rec["symbol"]] = rec["reason"]
        elif k == "symbol_clear":
            self._halted_symbols.pop(rec["symbol"], None)
        # rejected, cancel_request, reconcile, status_ignored: audit only, no state change.

    def _sub(self, bot_id: str) -> SubAccount:
        try:
            return self._subs[bot_id]
        except KeyError:
            raise KeyError(f"no sub-account for bot {bot_id}") from None

    def _open_orders(self, bot_id: str) -> list[Order]:
        return [o for o in self._orders.values() if o.bot_id == bot_id and o.status.is_open]

    def _orders_today(self, bot_id: str) -> int:
        today: date = self.clock().astimezone(NY).date()
        return sum(
            1 for o in self._orders.values()
            if o.bot_id == bot_id and o.created_ts.astimezone(NY).date() == today
        )


class Account:
    """The bot's view of its own sub-account. This is the northbound contract; it never changes."""

    def __init__(self, mgr: AccountManager, bot_id: str):
        self._m = mgr
        self.bot_id = bot_id

    @property
    def cash(self) -> Decimal:
        return self._m.snapshot(self.bot_id).cash

    @property
    def positions(self) -> dict[str, Position]:
        return self._m.snapshot(self.bot_id).positions

    def equity(self) -> Decimal:
        snap = self._m.snapshot(self.bot_id)
        return snap.equity({s: self._m.price(s) for s in snap.positions})

    def submit(self, order: OrderRequest) -> str:
        return self._m.submit(self.bot_id, order)

    def cancel(self, order_id: str) -> None:
        self._m.cancel(self.bot_id, order_id)

    def open_orders(self) -> list[Order]:
        return [o for o in self._m.orders(self.bot_id) if o.status.is_open]

    def fills(self, since: datetime | None = None) -> list[Fill]:
        return self._m.fills(self.bot_id, since)


# --- record decoding -----------------------------------------------------------------------------
def _dec(v):
    return None if v is None else Decimal(v)


def _request_from_dict(d: dict) -> OrderRequest:
    return OrderRequest(
        symbol=d["symbol"], side=Side(d["side"]), quantity=Decimal(d["quantity"]),
        order_type=OrderType(d["order_type"]), limit_price=_dec(d["limit_price"]),
        tif=TimeInForce(d["tif"]), currency=d["currency"],
    )


def _fill_from_dict(d: dict) -> Fill:
    return Fill(
        exec_id=d["exec_id"], order_id=d["order_id"], symbol=d["symbol"], side=Side(d["side"]),
        quantity=Decimal(d["quantity"]), price=Decimal(d["price"]), commission=Decimal(d["commission"]),
        ts=datetime.fromisoformat(d["ts"]),
    )


def _limits_from_dict(d: dict) -> BotLimits:
    kw = {}
    for f in fields(BotLimits):
        v = d[f.name]
        if f.name == "symbols":
            kw[f.name] = None if v is None else frozenset(v)
        elif f.name in ("max_orders_per_day", "max_open_orders"):
            kw[f.name] = int(v)
        elif f.name == "allow_margin":
            kw[f.name] = bool(v)
        else:
            kw[f.name] = Decimal(v)
    return BotLimits(**kw)
