"""Southbound broker interface, plus an in-memory broker for tests.

Live (IB Gateway through NautilusTrader's IB adapter) and backtest (NautilusTrader's simulated
exchange) implementations plug in here; the account layer and the bots above it do not change.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Protocol

from .models import ZERO, Fill, OrderStatus, OrderType, Side, TimeInForce


@dataclass(frozen=True)
class BrokerOrder:
    client_order_id: str  # "<bot_id>-<seq>" or "<bot_id>-s<slot>-<seq>"; sent to IBKR as orderRef
    symbol: str
    side: Side
    quantity: Decimal
    order_type: OrderType
    limit_price: Decimal | None
    tif: TimeInForce
    currency: str
    sec_type: str = "STK"  # "CASH" for USD.CAD forex (money manager only)


@dataclass(frozen=True)
class StatusUpdate:
    client_order_id: str
    status: OrderStatus  # only CANCELLED or REJECTED; fills arrive as Fill
    reason: str | None = None


FillHandler = Callable[[Fill], None]
StatusHandler = Callable[[StatusUpdate], None]


class Broker(Protocol):
    def connect(self, on_fill: FillHandler, on_status: StatusHandler) -> None: ...
    def submit(self, order: BrokerOrder) -> None: ...
    def cancel(self, client_order_id: str) -> None: ...
    def positions(self) -> dict[str, Decimal]: ...
    def is_shortable(self, symbol: str) -> bool: ...


class FakeBroker:
    """Test double. Fills only when the test calls fill(); can carry positions the layer did not make."""

    def __init__(self, shortable: set[str] | None = None):
        self.orders: dict[str, BrokerOrder] = {}
        self.cancel_requests: list[str] = []
        self.external: dict[str, Decimal] = {}
        self._pos: dict[str, Decimal] = {}
        self._shortable = shortable
        self._on_fill: FillHandler | None = None
        self._on_status: StatusHandler | None = None
        self._exec = 0

    def connect(self, on_fill: FillHandler, on_status: StatusHandler) -> None:
        self._on_fill, self._on_status = on_fill, on_status

    def submit(self, order: BrokerOrder) -> None:
        self.orders[order.client_order_id] = order

    def cancel(self, client_order_id: str) -> None:
        self.cancel_requests.append(client_order_id)

    def positions(self) -> dict[str, Decimal]:
        out = dict(self._pos)
        for s, q in self.external.items():
            out[s] = out.get(s, ZERO) + q
        return {s: q for s, q in out.items() if q != 0}

    def is_shortable(self, symbol: str) -> bool:
        return self._shortable is None or symbol in self._shortable

    # --- test controls -------------------------------------------------------------------------
    def fill(self, client_order_id: str, quantity, price, ts, commission="1") -> Fill:
        o = self.orders[client_order_id]
        self._exec += 1
        f = Fill(
            exec_id=f"x{self._exec}",
            order_id=client_order_id,
            symbol=o.symbol,
            side=o.side,
            quantity=Decimal(quantity),
            price=Decimal(price),
            commission=Decimal(commission),
            ts=ts,
        )
        self._pos[o.symbol] = self._pos.get(o.symbol, ZERO) + f.quantity * o.side.sign
        assert self._on_fill is not None
        self._on_fill(f)
        return f

    def confirm_cancel(self, client_order_id: str, reason: str = "cancelled") -> None:
        assert self._on_status is not None
        self._on_status(StatusUpdate(client_order_id, OrderStatus.CANCELLED, reason))

    def reject(self, client_order_id: str, reason: str) -> None:
        assert self._on_status is not None
        self._on_status(StatusUpdate(client_order_id, OrderStatus.REJECTED, reason))
