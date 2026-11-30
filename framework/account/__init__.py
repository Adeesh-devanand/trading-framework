"""Account layer: per-bot virtual sub-accounts over one IBKR account. See docs/ARCHITECTURE.md 3.5."""
from .audit import AuditLog, HaltSwitch
from .broker import Broker, BrokerOrder, FakeBroker, StatusUpdate
from .limits import AccountLimits, BotLimits, check_order
from .manager import Account, AccountManager
from .models import (
    FX_SYMBOL,
    MONEY_ID,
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
    parse_order_id,
)

__all__ = [
    "Account", "AccountLimits", "AccountManager", "FX_SYMBOL", "ForexRequest", "MONEY_ID", "parse_order_id", "AuditLog", "BotLimits", "Broker", "BrokerOrder", "FakeBroker",
    "Fill", "HaltSwitch", "Order", "OrderRejected", "OrderRequest", "OrderStatus", "OrderType",
    "Position", "Side", "StatusUpdate", "SubAccount", "TimeInForce", "check_order",
]
