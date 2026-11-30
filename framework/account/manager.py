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
from .limits import AccountLimits, BotLimits, check_order
from .models import (
    BOT_ID_RE,
    FX_SYMBOL,
    MONEY_ID,
    RESERVED_IDS,
    ZERO,
    Fill,
    ForexRequest,
    Order,
    OrderRejected,
    OrderRequest,
    OrderStatus,
    OrderType,
    Position,
    Side,
    SubAccount,
    TimeInForce,
    check_slot,
    parse_order_id,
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
        # Money manager state: the unallocated pool, per currency, and the entries block.
        self._pool: dict[str, Decimal] = {}
        self._entries_blocked: str | None = None
        # Latest known prices, from fills and mark records only (never the live price callback), so
        # replaying the log reproduces equity and day P&L exactly.
        self._marks: dict[str, Decimal] = {}
        # Daily-loss breaker. Per bot: NY day, equity at the start of that day, allocation changes
        # made that day, and that day's fills.
        self._account_limits = AccountLimits()
        self._day: dict[str, date] = {}
        self._base: dict[str, Decimal] = {}
        self._adj: dict[str, Decimal] = {}
        self._day_fills: dict[str, list[dict]] = {}
        self._trips: dict[str, dict] = {}
        self._account_trip: dict | None = None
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
        if bot_id in RESERVED_IDS:
            raise ValueError(f"bot id {bot_id!r} is reserved for the money manager")
        with self._lock:
            if bot_id in self._subs:
                raise ValueError(f"bot {bot_id} already has a sub-account")
            self._write("allocate", bot_id=bot_id, currency=currency, capital=Decimal(capital))
            self.set_limits(bot_id, limits)

    def set_limits(self, bot_id: str, limits: BotLimits) -> None:
        with self._lock:
            self._sub(bot_id)
            self._write("limits", bot_id=bot_id, limits=asdict(limits))

    def set_account_limits(self, limits: AccountLimits) -> None:
        with self._lock:
            self._write("account_limits", limits=asdict(limits))

    def account(self, bot_id: str) -> "Account":
        """The caller's handle. Its id is the caller identity for every call made through it.

        account("money") is the money manager's handle. Money actions on any other handle are refused.
        """
        with self._lock:
            if bot_id != MONEY_ID:
                self._sub(bot_id)
        return Account(self, bot_id)

    @staticmethod
    def owner_of(order_id: str) -> str:
        """The bot (or money) that owns an order id. Raises ValueError if the id is malformed."""
        return parse_order_id(order_id).bot_id

    # --- orders (northbound, called through Account) -------------------------------------------
    def submit(self, bot_id: str, req: OrderRequest, slot: int | None = None) -> str:
        """Place a stock order. slot (>= 0) puts "-s<slot>" in the order id for a slot-pool bot."""
        if slot is not None:
            check_slot(slot)
        with self._lock:
            sub = self._sub(bot_id)
            reasons: list[str] = []
            if self.halt.active():
                reasons.append("HALT switch is on")
            if self._account_trip is not None:
                reasons.append("account daily-loss breaker is tripped (operator must clear it)")
            if bot_id in self._trips:
                reasons.append(f"daily-loss breaker is tripped for {bot_id} (operator must clear it)")
            if self._entries_blocked is not None and not self._reduce_only(bot_id, sub, req):
                reasons.append(f"new entries are blocked by the money manager: {self._entries_blocked}")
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

            order_id = self._next_order_id(bot_id, slot)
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
            self._check_breakers()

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
            # USD.CAD is booked in the money pool, not in a bot ledger.
            broker = {s: q for s, q in self.broker.positions().items() if s != FX_SYMBOL}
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

    # --- marks and the daily-loss breaker -------------------------------------------------------
    def update_marks(self, prices: dict[str, Decimal]) -> None:
        """Record latest prices (audited, because equity and day P&L depend on them), then check the
        breakers. Fills also update the mark of their symbol."""
        with self._lock:
            clean = {s: Decimal(p) for s, p in prices.items()}
            if any(p <= 0 for p in clean.values()):
                raise ValueError("marks must be positive")
            self._write("marks", prices=clean)
            self._check_breakers()

    def day_pnl(self, bot_id: str) -> Decimal:
        """Equity now minus equity at the start of the NY day, less allocation changes made today."""
        with self._lock:
            return self._day_pnl(self._sub(bot_id))

    def breaker_status(self) -> dict:
        with self._lock:
            return {"bots": {b: dict(t) for b, t in self._trips.items()},
                    "account": None if self._account_trip is None else dict(self._account_trip)}

    def clear_breaker(self, operator: str, reason: str, bot_id: str | None = None) -> None:
        """OPERATOR ONLY. Clear one bot's trip (bot_id) or the account-wide trip (None, which also
        removes the HALT file). Not on Account, so a bot cannot reach it. A new NY day never clears a
        trip. Clearing re-bases day P&L to zero from now, so the same loss does not re-trip at once."""
        if not operator or not reason:
            raise ValueError("clear_breaker needs an operator name and a reason")
        with self._lock:
            if bot_id is None:
                if self._account_trip is None:
                    return
            elif bot_id not in self._trips:
                return
            self._write("breaker_clear", operator=operator, reason=reason,
                        scope="account" if bot_id is None else "bot", bot_id=bot_id)
            if bot_id is None:
                self.halt.clear()

    # --- money manager (caller must be "money") -------------------------------------------------
    def deposit(self, caller: str, currency: str, amount: Decimal) -> None:
        self._pool_change(caller, "deposit", currency, amount)

    def withdraw(self, caller: str, currency: str, amount: Decimal) -> None:
        self._pool_change(caller, "withdrawal", currency, amount)

    def move_cash(self, caller: str, bot_id: str, amount: Decimal) -> None:
        """Move cash between the pool and a bot: amount > 0 pool -> bot, amount < 0 bot -> pool."""
        with self._lock:
            self._require_money(caller, "change allocation")
            sub = self._sub(bot_id)
            amount = Decimal(amount)
            if amount == 0:
                raise ValueError("amount must not be zero")
            if amount > 0 and self._pool.get(sub.currency, ZERO) < amount:
                self._refuse(caller, "change allocation", [
                    f"pool has {self._pool.get(sub.currency, ZERO)} {sub.currency}, need {amount}"])
            if amount < 0 and sub.cash + amount < 0:
                self._refuse(caller, "change allocation", [
                    f"{bot_id} has {sub.cash} cash, cannot take back {-amount}"])
            self._write("allocation_change", bot_id=bot_id, currency=sub.currency, amount=amount)

    def block_entries(self, caller: str, reason: str) -> None:
        with self._lock:
            self._require_money(caller, "block entries")
            if not reason:
                raise ValueError("block_entries needs a reason")
            self._write("entries_blocked", blocked=True, reason=reason)

    def unblock_entries(self, caller: str) -> None:
        with self._lock:
            self._require_money(caller, "unblock entries")
            if self._entries_blocked is not None:
                self._write("entries_blocked", blocked=False, reason=None)

    def submit_forex(self, caller: str, req: ForexRequest) -> str:
        with self._lock:
            self._require_money(caller, "forex order")
            reasons: list[str] = []
            if self.halt.active():
                reasons.append("HALT switch is on")
            if not reasons:
                try:
                    reasons = self._check_forex(req)
                except Exception as e:  # no price: refuse, never guess
                    reasons = [f"pre-trade check failed: {type(e).__name__}: {e}"]
            if reasons:
                self._write("rejected", bot_id=MONEY_ID, request=asdict(req), reasons=reasons)
                raise OrderRejected(reasons)
            order_id = self._next_order_id(MONEY_ID, None)
            self._write("accepted", bot_id=MONEY_ID, order_id=order_id, request=asdict(req))
            try:
                self.broker.submit(BrokerOrder(
                    client_order_id=order_id, symbol=FX_SYMBOL, side=req.side, quantity=req.quantity,
                    order_type=req.order_type, limit_price=req.limit_price, tif=req.tif,
                    currency=req.currency, sec_type=req.sec_type))
            except Exception as e:
                self._write("status", order_id=order_id, status=OrderStatus.REJECTED,
                            reason=f"broker submit failed: {type(e).__name__}: {e}")
                raise OrderRejected([f"broker submit failed: {e}"]) from e
            return order_id

    def pool(self, currency: str) -> Decimal:
        with self._lock:
            return self._pool.get(currency, ZERO)

    def entries_blocked(self) -> str | None:
        with self._lock:
            return self._entries_blocked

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
        self._roll(ts)
        if k == "allocate":
            cap = Decimal(rec["capital"])
            b = rec["bot_id"]
            self._subs[b] = SubAccount(b, rec["currency"], cash=cap, allocated=cap)
            self._fills[b] = []
            self._day[b], self._base[b], self._adj[b], self._day_fills[b] = (
                ts.astimezone(NY).date(), ZERO, cap, [])
        elif k == "limits":
            self._limits[rec["bot_id"]] = _limits_from_dict(rec["limits"])
        elif k == "accepted":
            self._seq += 1
            if parse_order_id(rec["order_id"]).bot_id != rec["bot_id"]:
                raise ValueError(f"order id {rec['order_id']} does not belong to {rec['bot_id']}")
            decode = _fx_request_from_dict if rec["bot_id"] == MONEY_ID else _request_from_dict
            self._orders[rec["order_id"]] = Order(
                rec["order_id"], rec["bot_id"], decode(rec["request"]), created_ts=ts
            )
        elif k == "fill":
            f = _fill_from_dict(rec["fill"])
            self._exec_ids.add(f.exec_id)
            o = self._orders[f.order_id]
            o.filled_quantity += f.quantity
            if o.status.is_open:
                o.status = OrderStatus.FILLED if o.filled_quantity >= o.request.quantity else OrderStatus.PARTIAL
            if rec["bot_id"] == MONEY_ID:  # forex: USD bought = CAD paid; commission is charged in CAD
                self._pool["USD"] = self._pool.get("USD", ZERO) + f.quantity * f.side.sign
                self._pool["CAD"] = (self._pool.get("CAD", ZERO)
                                     - f.quantity * f.price * f.side.sign - f.commission)
                self._fills.setdefault(MONEY_ID, []).append(f)
            else:
                sub = self._subs[rec["bot_id"]]
                before = sub.realized_pnl
                sub.apply_fill(f)
                self._marks[f.symbol] = f.price
                self._day_fills[rec["bot_id"]].append({
                    "exec_id": f.exec_id, "order_id": f.order_id, "symbol": f.symbol,
                    "side": f.side.value, "quantity": str(f.quantity), "price": str(f.price),
                    "commission": str(f.commission), "realized_pnl": str(sub.realized_pnl - before),
                    "ts": f.ts.isoformat()})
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
        elif k == "marks":
            self._marks.update({s: Decimal(p) for s, p in rec["prices"].items()})
        elif k == "deposit":
            self._pool[rec["currency"]] = self._pool.get(rec["currency"], ZERO) + Decimal(rec["amount"])
        elif k == "withdrawal":
            self._pool[rec["currency"]] = self._pool.get(rec["currency"], ZERO) - Decimal(rec["amount"])
        elif k == "allocation_change":
            sub = self._subs[rec["bot_id"]]
            amt = Decimal(rec["amount"])
            sub.cash += amt
            sub.allocated += amt
            self._adj[sub.bot_id] += amt
            self._pool[rec["currency"]] = self._pool.get(rec["currency"], ZERO) - amt
        elif k == "entries_blocked":
            self._entries_blocked = rec["reason"] if rec["blocked"] else None
        elif k == "account_limits":
            self._account_limits = _account_limits_from_dict(rec["limits"])
        elif k == "breaker_trip":
            if rec["scope"] == "account":
                self._account_trip = rec
            else:
                self._trips[rec["bot_id"]] = rec
        elif k == "breaker_clear":
            if rec["scope"] == "account":
                self._account_trip = None
                rebase = list(self._subs.values())
            else:
                self._trips.pop(rec["bot_id"], None)
                rebase = [self._subs[rec["bot_id"]]]
            for sub in rebase:
                self._base[sub.bot_id] = self._equity(sub)
                self._adj[sub.bot_id] = ZERO
                self._day_fills[sub.bot_id] = []
        elif k == "symbol_halt":
            self._halted_symbols[rec["symbol"]] = rec["reason"]
        elif k == "symbol_clear":
            self._halted_symbols.pop(rec["symbol"], None)
        # rejected, refused, cancel_request, reconcile, status_ignored: audit only, no state change.

    def _next_order_id(self, bot_id: str, slot: int | None) -> str:
        mid = "" if slot is None else f"s{slot}-"
        return f"{bot_id}-{mid}{self._seq + 1:06d}"

    def _roll(self, ts: datetime) -> None:
        """Start a new NY day for every bot: baseline = equity at the first record of that day."""
        d = ts.astimezone(NY).date()
        for b, sub in self._subs.items():
            if self._day[b] < d:
                self._day[b], self._base[b], self._adj[b], self._day_fills[b] = (
                    d, self._equity(sub), ZERO, [])

    def _equity(self, sub: SubAccount) -> Decimal:
        pos = sum((p.quantity * self._marks.get(s, p.avg_cost) for s, p in sub.positions.items()), ZERO)
        return sub.cash + pos

    def _day_pnl(self, sub: SubAccount) -> Decimal:
        return self._equity(sub) - self._base[sub.bot_id] - self._adj[sub.bot_id]

    def _check_breakers(self) -> None:
        """Live path only: decide trips, then write them as records (replay applies the records)."""
        day = self.clock().astimezone(NY).date().isoformat()
        pnl = {b: self._day_pnl(sub) for b, sub in self._subs.items()}

        def losing(bots) -> list[dict]:
            return [dict(f, bot_id=b) for b in bots for f in self._day_fills[b]
                    if Decimal(f["realized_pnl"]) < 0]

        for b, lim in self._limits.items():
            cap = lim.max_daily_loss
            if cap is not None and b not in self._trips and -pnl[b] >= cap:
                self._write("breaker_trip", scope="bot", bot_id=b, day=day, day_pnl=pnl[b], limit=cap,
                            losing_fills=losing([b]))
        cap = self._account_limits.max_daily_loss
        total = sum(pnl.values(), ZERO)
        if cap is not None and self._account_trip is None and -total >= cap:
            self._write("breaker_trip", scope="account", bot_id=None, day=day, day_pnl=total, limit=cap,
                        bot_day_pnl=pnl, losing_fills=losing(list(self._subs)))
            self.halt.set(f"account daily-loss breaker {day}: {total} <= -{cap}")

    def _require_money(self, caller: str, action: str) -> None:
        if caller != MONEY_ID:
            self._refuse(caller, action, [f"{action} is reserved for the money manager; "
                                          f"caller {caller!r} is not allowed"])

    def _refuse(self, caller: str, action: str, reasons: list[str]) -> None:
        self._write("refused", caller=caller, action=action, reasons=reasons)
        raise OrderRejected(reasons)

    def _pool_change(self, caller: str, kind: str, currency: str, amount: Decimal) -> None:
        with self._lock:
            self._require_money(caller, kind)
            amount = Decimal(amount)
            if amount <= 0:
                raise ValueError("amount must be positive")
            if currency not in ("USD", "CAD"):
                raise ValueError(f"unsupported currency {currency!r}")
            if kind == "withdrawal" and self._pool.get(currency, ZERO) < amount:
                self._refuse(caller, kind, [f"pool has {self._pool.get(currency, ZERO)} {currency}, "
                                            f"cannot withdraw {amount}"])
            self._write(kind, currency=currency, amount=amount)

    def _check_forex(self, req: ForexRequest) -> list[str]:
        open_fx = [o for o in self._orders.values() if o.bot_id == MONEY_ID and o.status.is_open]
        if req.side is Side.BUY:  # buys USD, pays CAD
            def px(r):
                return r.limit_price if r.limit_price is not None else self.price(FX_SYMBOL)
            need = sum((o.remaining * px(o.request) for o in open_fx if o.request.side is Side.BUY), ZERO)
            need += req.quantity * px(req)
            have = self._pool.get("CAD", ZERO)
            return [f"open buys need {need:.2f} CAD, pool has {have}"] if need > have else []
        need = sum((o.remaining for o in open_fx if o.request.side is Side.SELL), ZERO) + req.quantity
        have = self._pool.get("USD", ZERO)
        return [f"open sells need {need} USD, pool has {have}"] if need > have else []

    def _reduce_only(self, bot_id: str, sub: SubAccount, req: OrderRequest) -> bool:
        """True if the order, with the bot's open orders on that side, can only shrink the position.
        An order that would flip through zero is not reduce-only."""
        pos = sub.position(req.symbol)
        if pos == 0 or (pos > 0) == (req.side is Side.BUY):
            return False
        pending = sum((o.remaining for o in self._open_orders(bot_id)
                       if o.request.symbol == req.symbol and o.request.side is req.side), ZERO)
        return req.quantity + pending <= abs(pos)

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

    def submit(self, order: OrderRequest, slot: int | None = None) -> str:
        return self._m.submit(self.bot_id, order, slot)

    def cancel(self, order_id: str) -> None:
        self._m.cancel(self.bot_id, order_id)

    def open_orders(self) -> list[Order]:
        return [o for o in self._m.orders(self.bot_id) if o.status.is_open]

    def fills(self, since: datetime | None = None) -> list[Fill]:
        return self._m.fills(self.bot_id, since)

    # Money-manager actions. Every one is refused (and audited) unless this handle is "money".
    def deposit(self, currency: str, amount: Decimal) -> None:
        self._m.deposit(self.bot_id, currency, amount)

    def withdraw(self, currency: str, amount: Decimal) -> None:
        self._m.withdraw(self.bot_id, currency, amount)

    def move_cash(self, bot_id: str, amount: Decimal) -> None:
        self._m.move_cash(self.bot_id, bot_id, amount)

    def place_forex(self, order: ForexRequest) -> str:
        return self._m.submit_forex(self.bot_id, order)

    def block_entries(self, reason: str) -> None:
        self._m.block_entries(self.bot_id, reason)

    def unblock_entries(self) -> None:
        self._m.unblock_entries(self.bot_id)


# --- record decoding -----------------------------------------------------------------------------
def _dec(v):
    return None if v is None else Decimal(v)


def _request_from_dict(d: dict) -> OrderRequest:
    return OrderRequest(
        symbol=d["symbol"], side=Side(d["side"]), quantity=Decimal(d["quantity"]),
        order_type=OrderType(d["order_type"]), limit_price=_dec(d["limit_price"]),
        tif=TimeInForce(d["tif"]), currency=d["currency"],
    )


def _fx_request_from_dict(d: dict) -> ForexRequest:
    return ForexRequest(
        side=Side(d["side"]), quantity=Decimal(d["quantity"]), order_type=OrderType(d["order_type"]),
        limit_price=_dec(d["limit_price"]), tif=TimeInForce(d["tif"]),
    )


def _account_limits_from_dict(d: dict) -> AccountLimits:
    return AccountLimits(max_daily_loss=_dec(d.get("max_daily_loss")))


def _fill_from_dict(d: dict) -> Fill:
    return Fill(
        exec_id=d["exec_id"], order_id=d["order_id"], symbol=d["symbol"], side=Side(d["side"]),
        quantity=Decimal(d["quantity"]), price=Decimal(d["price"]), commission=Decimal(d["commission"]),
        ts=datetime.fromisoformat(d["ts"]),
    )


def _limits_from_dict(d: dict) -> BotLimits:
    kw = {}
    for f in fields(BotLimits):
        v = d.get(f.name) if f.name == "max_daily_loss" else d[f.name]
        if f.name == "symbols":
            kw[f.name] = None if v is None else frozenset(v)
        elif f.name in ("max_orders_per_day", "max_open_orders"):
            kw[f.name] = int(v)
        elif f.name == "allow_margin":
            kw[f.name] = bool(v)
        elif f.name == "max_daily_loss":
            kw[f.name] = _dec(v)
        else:
            kw[f.name] = Decimal(v)
    return BotLimits(**kw)
