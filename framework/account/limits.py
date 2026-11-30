"""Per-bot limits and the pre-trade check.

Exposure checks are worst case over the bot's open orders: for each symbol the check takes the
position if every open buy fills (hi) and if every open sell fills (lo), and uses whichever is larger.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Iterable

from .models import ZERO, Order, OrderRequest, OrderType, Side, SubAccount


@dataclass(frozen=True)
class BotLimits:
    max_order_notional: Decimal
    max_position_notional: Decimal
    max_gross_exposure: Decimal
    max_net_exposure: Decimal
    max_short_exposure: Decimal = ZERO  # 0 = this bot may not short
    max_orders_per_day: int = 50
    max_open_orders: int = 20
    allow_margin: bool = False  # False: buys must be covered by the bot's own cash
    symbols: frozenset[str] | None = None  # allowlist; None = any symbol
    market_buffer: Decimal = Decimal("0.02")  # market buys are priced at ref * (1 + buffer) for checks
    max_daily_loss: Decimal | None = None  # dollars per New York day; None = breaker off for this bot


@dataclass(frozen=True)
class AccountLimits:
    max_daily_loss: Decimal | None = None  # dollars per New York day, all bots summed; None = off


def check_order(
    sub: SubAccount,
    limits: BotLimits,
    open_orders: Iterable[Order],
    req: OrderRequest,
    price: Callable[[str], Decimal],
    orders_today: int,
    shortable: Callable[[str], bool],
) -> list[str]:
    """Return every limit the order would break. Empty list = allowed."""
    reasons: list[str] = []
    open_orders = list(open_orders)

    def check_price(o: OrderRequest) -> Decimal:
        if o.order_type is OrderType.LIMIT:
            return o.limit_price  # type: ignore[return-value]
        ref = price(o.symbol)
        return ref * (1 + limits.market_buffer) if o.side is Side.BUY else ref

    if limits.symbols is not None and req.symbol not in limits.symbols:
        reasons.append(f"{req.symbol} is not in this bot's symbol allowlist")
    if req.currency != sub.currency:
        reasons.append(f"order currency {req.currency} differs from sub-account currency {sub.currency}")
    if orders_today >= limits.max_orders_per_day:
        reasons.append(f"orders per day limit reached ({limits.max_orders_per_day})")
    if len(open_orders) >= limits.max_open_orders:
        reasons.append(f"open orders limit reached ({limits.max_open_orders})")

    notional = req.quantity * check_price(req)
    if notional > limits.max_order_notional:
        reasons.append(f"order notional {notional:.2f} > max {limits.max_order_notional}")

    # Worst-case positions per symbol, including the new order.
    pending = open_orders + [_as_order(req)]
    hi: dict[str, Decimal] = {s: p.quantity for s, p in sub.positions.items()}
    lo: dict[str, Decimal] = dict(hi)
    buy_cash = ZERO
    for o in pending:
        r = o.request
        rem = o.remaining
        hi.setdefault(r.symbol, ZERO)
        lo.setdefault(r.symbol, ZERO)
        if r.side is Side.BUY:
            hi[r.symbol] += rem
            buy_cash += rem * check_price(r)
        else:
            lo[r.symbol] -= rem

    px = {s: price(s) for s in hi}
    gross = short = net_hi = net_lo = ZERO
    for s in hi:
        worst = max(abs(hi[s]), abs(lo[s])) * px[s]
        gross += worst
        short += max(ZERO, -lo[s]) * px[s]
        net_hi += hi[s] * px[s]
        net_lo += lo[s] * px[s]
        if s == req.symbol and worst > limits.max_position_notional:
            reasons.append(f"{s} position could reach {worst:.2f} > max {limits.max_position_notional}")

    if gross > limits.max_gross_exposure:
        reasons.append(f"gross exposure could reach {gross:.2f} > max {limits.max_gross_exposure}")
    net = max(abs(net_hi), abs(net_lo))
    if net > limits.max_net_exposure:
        reasons.append(f"net exposure could reach {net:.2f} > max {limits.max_net_exposure}")

    opens_short = req.side is Side.SELL and lo[req.symbol] < 0
    if opens_short:
        if limits.max_short_exposure <= 0:
            reasons.append("this bot may not short")
        elif short > limits.max_short_exposure:
            reasons.append(f"short exposure could reach {short:.2f} > max {limits.max_short_exposure}")
        if not shortable(req.symbol):
            reasons.append(f"{req.symbol} is not shortable now")

    if req.side is Side.BUY and not limits.allow_margin and buy_cash > sub.cash:
        reasons.append(f"open buys need {buy_cash:.2f} cash, bot has {sub.cash:.2f} (margin not allowed)")
    return reasons


def _as_order(req: OrderRequest) -> Order:
    from datetime import datetime, timezone

    # Placeholder only; the timestamp is never read. Components never read the wall clock.
    placeholder_ts = datetime.min.replace(tzinfo=timezone.utc)
    return Order(order_id="<new>", bot_id="<new>", request=req, created_ts=placeholder_ts)
