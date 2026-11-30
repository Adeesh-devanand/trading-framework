"""Value types shared by the account layer, its brokers and the bot SDK."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum

ZERO = Decimal(0)

# Bot ids prefix every order id ("<bot_id>-<seq>"), so they must not contain "-".
BOT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")

# The money manager's principal id. Not a bot: it cannot be registered with add_bot.
MONEY_ID = "money"
RESERVED_IDS = frozenset({MONEY_ID})
# The only forex contract: IBKR secType CASH, USD.CAD. A buy buys USD and pays CAD.
FX_SYMBOL = "USD.CAD"
FX_SEC_TYPE = "CASH"

# "<bot_id>-<seq>" or "<bot_id>-s<slot>-<seq>". Bot ids contain no "-", so the first "-" ends the
# bot id. A slot is a canonical non-negative integer (no leading zeros) and always has an "s" prefix.
ORDER_ID_RE = re.compile(r"([a-z][a-z0-9_]{0,31})-(?:s(0|[1-9][0-9]{0,8})-)?([0-9]{1,12})")


@dataclass(frozen=True)
class ParsedOrderId:
    bot_id: str
    slot: int | None
    seq: int


def parse_order_id(order_id: str) -> ParsedOrderId:
    """Split an order id into bot id, optional slot and sequence. Raises ValueError if malformed."""
    m = ORDER_ID_RE.fullmatch(order_id) if isinstance(order_id, str) else None
    if m is None:
        raise ValueError(f"malformed order id {order_id!r}")
    return ParsedOrderId(m.group(1), None if m.group(2) is None else int(m.group(2)), int(m.group(3)))


def check_slot(slot: object) -> int:
    if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot <= 999_999_999:
        raise ValueError(f"slot must be a non-negative integer, got {slot!r}")
    return slot


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1


class OrderType(str, Enum):
    MARKET = "MKT"
    LIMIT = "LMT"


class TimeInForce(str, Enum):
    # IBKR applies the account default (with a warning) when TIF is missing, so it is always explicit.
    DAY = "DAY"
    GTC = "GTC"
    OPG = "OPG"  # market or limit on open


class OrderStatus(str, Enum):
    SUBMITTED = "SUBMITTED"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

    @property
    def is_open(self) -> bool:
        return self in (OrderStatus.SUBMITTED, OrderStatus.PARTIAL)


class OrderRejected(Exception):
    """Raised by Account.submit when the account layer refuses an order. Nothing reached the broker."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class OrderRequest:
    """What a bot asks for. Stocks only in V1, whole shares."""

    symbol: str
    side: Side
    quantity: Decimal
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    tif: TimeInForce = TimeInForce.DAY
    currency: str = "USD"

    def __post_init__(self) -> None:
        if not SYMBOL_RE.match(self.symbol):
            raise ValueError(f"bad symbol {self.symbol!r}")
        q = Decimal(self.quantity)
        if q <= 0 or q != q.to_integral_value():
            raise ValueError("quantity must be a positive whole number of shares")
        object.__setattr__(self, "quantity", q)
        if self.order_type is OrderType.LIMIT:
            if self.limit_price is None or Decimal(self.limit_price) <= 0:
                raise ValueError("limit order needs a positive limit_price")
            object.__setattr__(self, "limit_price", Decimal(self.limit_price))
        elif self.limit_price is not None:
            raise ValueError("market order cannot carry a limit_price")

    @property
    def signed_quantity(self) -> Decimal:
        return self.quantity * self.side.sign


@dataclass(frozen=True)
class ForexRequest:
    """A USD.CAD order. Only the money manager may place one. Quantity is in USD."""

    side: Side
    quantity: Decimal
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None  # CAD per USD
    tif: TimeInForce = TimeInForce.DAY

    def __post_init__(self) -> None:
        q = Decimal(self.quantity)
        if q <= 0 or q != q.to_integral_value():
            raise ValueError("quantity must be a positive whole number of USD")
        object.__setattr__(self, "quantity", q)
        if self.order_type is OrderType.LIMIT:
            if self.limit_price is None or Decimal(self.limit_price) <= 0:
                raise ValueError("limit order needs a positive limit_price")
            object.__setattr__(self, "limit_price", Decimal(self.limit_price))
        elif self.limit_price is not None:
            raise ValueError("market order cannot carry a limit_price")

    @property
    def symbol(self) -> str:
        return FX_SYMBOL

    @property
    def currency(self) -> str:  # quote currency
        return "CAD"

    @property
    def sec_type(self) -> str:
        return FX_SEC_TYPE


@dataclass
class Order:
    order_id: str
    bot_id: str
    request: "OrderRequest | ForexRequest"
    created_ts: datetime
    status: OrderStatus = OrderStatus.SUBMITTED
    filled_quantity: Decimal = ZERO
    reason: str | None = None

    @property
    def slot(self) -> int | None:
        return parse_order_id(self.order_id).slot

    @property
    def remaining(self) -> Decimal:
        return self.request.quantity - self.filled_quantity if self.status.is_open else ZERO


@dataclass(frozen=True)
class Fill:
    exec_id: str  # broker execution id; fills are idempotent on it
    order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    commission: Decimal
    ts: datetime


@dataclass
class Position:
    """Signed quantity (negative = short) with average-cost basis."""

    symbol: str
    quantity: Decimal = ZERO
    avg_cost: Decimal = ZERO
    realized_pnl: Decimal = ZERO

    def apply(self, side: Side, quantity: Decimal, price: Decimal) -> Decimal:
        """Apply a fill and return the P&L it realized (before commission)."""
        signed = quantity * side.sign
        q = self.quantity
        realized = ZERO
        if q == 0 or (q > 0) == (signed > 0):
            new_q = q + signed
            self.avg_cost = (abs(q) * self.avg_cost + quantity * price) / abs(new_q)
            self.quantity = new_q
        else:
            closing = min(quantity, abs(q))
            realized = closing * (price - self.avg_cost) * (1 if q > 0 else -1)
            new_q = q + signed
            if new_q == 0:
                self.avg_cost = ZERO
            elif (new_q > 0) != (q > 0):  # flipped through zero: remainder opens at the fill price
                self.avg_cost = price
            self.quantity = new_q
        self.realized_pnl += realized
        return realized


@dataclass
class SubAccount:
    """One bot's virtual slice of the IBKR account."""

    bot_id: str
    currency: str
    cash: Decimal
    allocated: Decimal
    positions: dict[str, Position] = field(default_factory=dict)
    commissions: Decimal = ZERO
    borrow_fees: Decimal = ZERO
    realized_pnl: Decimal = ZERO

    def position(self, symbol: str) -> Decimal:
        p = self.positions.get(symbol)
        return p.quantity if p else ZERO

    def apply_fill(self, fill: Fill) -> None:
        pos = self.positions.setdefault(fill.symbol, Position(fill.symbol))
        self.realized_pnl += pos.apply(fill.side, fill.quantity, fill.price)
        self.cash -= fill.quantity * fill.price * fill.side.sign + fill.commission
        self.commissions += fill.commission
        if pos.quantity == 0:
            del self.positions[fill.symbol]

    def equity(self, prices: dict[str, Decimal]) -> Decimal:
        return self.cash + sum((p.quantity * prices[s] for s, p in self.positions.items()), ZERO)
