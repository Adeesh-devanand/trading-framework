from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from framework.account import (
    AccountManager,
    AuditLog,
    BotLimits,
    FakeBroker,
    HaltSwitch,
    OrderRejected,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)  # 10:00 New York

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


PRICES = {"SPY": D("700"), "AAPL": D("200"), "KO": D("60")}

LIMITS = BotLimits(
    max_order_notional=D("5000"),
    max_position_notional=D("6000"),
    max_gross_exposure=D("10000"),
    max_net_exposure=D("10000"),
    max_short_exposure=D("3000"),
    max_orders_per_day=5,
    max_open_orders=3,
)


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    broker = FakeBroker(shortable={"SPY", "AAPL"})
    audit_path = tmp_path / "audit.jsonl"
    halt = HaltSwitch(tmp_path / "HALT")
    mgr = AccountManager(broker, AuditLog(audit_path, fsync=False), halt, PRICES.__getitem__, clock)
    mgr.add_bot("swing", D("10000"), LIMITS)
    mgr.add_bot("port", D("10000"), LIMITS)
    return mgr, broker, clock, tmp_path


def buy(sym, qty, **kw):
    return OrderRequest(sym, Side.BUY, D(qty), **kw)


def sell(sym, qty, **kw):
    return OrderRequest(sym, Side.SELL, D(qty), **kw)


def test_buy_fill_updates_ledger(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("AAPL", 10))
    assert oid == "swing-000001"
    broker.fill(oid, 10, "201", clock(), commission="1")
    assert acct.cash == D("10000") - D("2010") - D("1")
    assert acct.positions["AAPL"].quantity == 10
    assert acct.positions["AAPL"].avg_cost == D("201")
    assert acct.open_orders() == []


def test_order_ids_carry_bot_prefix_and_never_repeat(env):
    mgr, *_ = env
    a = mgr.account("swing").submit(buy("KO", 1))
    b = mgr.account("port").submit(buy("KO", 1))
    assert (a, b) == ("swing-000001", "port-000002")


def test_limits_reject_before_broker(env):
    mgr, broker, *_ = env
    acct = mgr.account("swing")
    with pytest.raises(OrderRejected) as e:
        acct.submit(buy("SPY", 8))  # 8 * 700 * 1.02 > 5000 order notional
    assert any("order notional" in r for r in e.value.reasons)
    assert broker.orders == {}


def test_open_orders_count_toward_exposure(env):
    mgr, *_ = env
    acct = mgr.account("swing")
    acct.submit(buy("AAPL", 20, order_type=OrderType.LIMIT, limit_price=D("200")))  # 4000
    with pytest.raises(OrderRejected) as e:
        acct.submit(buy("AAPL", 20, order_type=OrderType.LIMIT, limit_price=D("200")))  # 8000 > 6000
    assert any("AAPL position could reach" in r for r in e.value.reasons)


def test_cash_check_without_margin(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("AAPL", 24, order_type=OrderType.LIMIT, limit_price=D("200")))
    broker.fill(oid, 24, "200", clock())
    oid = acct.submit(buy("SPY", 5, order_type=OrderType.LIMIT, limit_price=D("700")))
    broker.fill(oid, 5, "700", clock())  # cash now about 1700
    with pytest.raises(OrderRejected) as e:
        acct.submit(buy("KO", 40, order_type=OrderType.LIMIT, limit_price=D("60")))  # 2400
    assert any("margin not allowed" in r for r in e.value.reasons)


def test_short_and_cover(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    oid = acct.submit(sell("AAPL", 10))
    broker.fill(oid, 10, "200", clock(), commission="0")
    assert acct.positions["AAPL"].quantity == -10
    assert acct.cash == D("12000")
    oid = acct.submit(buy("AAPL", 10))
    broker.fill(oid, 10, "190", clock(), commission="0")
    assert "AAPL" not in acct.positions
    assert acct.cash == D("10100")
    assert mgr.snapshot("swing").realized_pnl == D("100")


def test_short_limits(env):
    mgr, *_ = env
    acct = mgr.account("swing")
    with pytest.raises(OrderRejected) as e:
        acct.submit(sell("KO", 10))
    assert any("not shortable" in r for r in e.value.reasons)
    with pytest.raises(OrderRejected) as e:
        acct.submit(sell("AAPL", 20))  # 4000 short > 3000
    assert any("short exposure" in r for r in e.value.reasons)


def test_bot_without_short_permission(env):
    mgr, *_ = env
    mgr.add_bot("longonly", D("5000"), BotLimits(D("5000"), D("5000"), D("5000"), D("5000")))
    with pytest.raises(OrderRejected) as e:
        mgr.account("longonly").submit(sell("AAPL", 1))
    assert "this bot may not short" in e.value.reasons


def test_two_bots_same_symbol_opposite_directions(env):
    mgr, broker, clock, _ = env
    a, b = mgr.account("swing"), mgr.account("port")
    broker.fill(a.submit(buy("AAPL", 15)), 15, "200", clock())
    broker.fill(b.submit(sell("AAPL", 5)), 5, "200", clock())  # B shorts; it cannot touch A's shares
    assert a.positions["AAPL"].quantity == 15
    assert b.positions["AAPL"].quantity == -5
    assert broker.positions() == {"AAPL": D("10")}
    assert mgr.reconcile() == {}


def test_reconcile_mismatch_halts_symbol(env):
    mgr, broker, clock, _ = env
    broker.fill(mgr.account("swing").submit(buy("AAPL", 5)), 5, "200", clock())
    broker.external["AAPL"] = D("3")  # someone traded the account outside the layer
    assert mgr.reconcile() == {"AAPL": (D("5"), D("8"))}
    assert "AAPL" in mgr.halted_symbols()
    with pytest.raises(OrderRejected):
        mgr.account("port").submit(buy("AAPL", 1))
    mgr.account("port").submit(buy("KO", 1))  # other symbols still trade
    mgr.clear_symbol("AAPL", "checked by hand")
    mgr.account("port").submit(buy("AAPL", 1))


def test_halt_blocks_new_orders_but_not_cancels(env):
    mgr, broker, _, tmp = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("KO", 1, order_type=OrderType.LIMIT, limit_price=D("50")))
    (tmp / "HALT").write_text("stop")
    with pytest.raises(OrderRejected) as e:
        acct.submit(buy("KO", 1))
    assert e.value.reasons == ["HALT switch is on"]
    acct.cancel(oid)
    assert broker.cancel_requests == [oid]
    broker.confirm_cancel(oid)
    assert acct.open_orders() == []


def test_bot_cannot_cancel_another_bots_order(env):
    mgr, *_ = env
    oid = mgr.account("swing").submit(buy("KO", 1))
    with pytest.raises(KeyError):
        mgr.account("port").cancel(oid)


def test_partial_fill_then_cancel(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("KO", 10, order_type=OrderType.LIMIT, limit_price=D("60")))
    broker.fill(oid, 4, "60", clock())
    (o,) = acct.open_orders()
    assert o.status is OrderStatus.PARTIAL and o.remaining == 6
    acct.cancel(oid)
    broker.confirm_cancel(oid)
    assert acct.open_orders() == []
    assert acct.positions["KO"].quantity == 4


def test_duplicate_execution_is_ignored(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("KO", 10))
    f = broker.fill(oid, 10, "60", clock())
    mgr._on_fill(f)  # broker resends after reconnect
    assert acct.positions["KO"].quantity == 10


def test_unknown_order_fill_halts_symbol(env):
    mgr, broker, clock, _ = env
    from framework.account import Fill

    mgr._on_fill(Fill("ext1", "manual-1", "SPY", Side.BUY, D("1"), D("700"), D("1"), clock()))
    assert "SPY" in mgr.halted_symbols()


def test_overfill_is_booked_and_halts(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("KO", 5))
    broker.fill(oid, 7, "60", clock())
    assert acct.positions["KO"].quantity == 7
    assert "KO" in mgr.halted_symbols()


def test_orders_per_day_resets_on_new_ny_day(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    for _ in range(5):
        broker.fill(acct.submit(buy("KO", 1)), 1, "60", clock())
    with pytest.raises(OrderRejected) as e:
        acct.submit(buy("KO", 1))
    assert any("orders per day" in r for r in e.value.reasons)
    clock.advance(days=1)
    acct.submit(buy("KO", 1))


def test_missing_price_rejects(env):
    mgr, *_ = env
    with pytest.raises(OrderRejected) as e:
        mgr.account("swing").submit(buy("MSFT", 1))
    assert "pre-trade check failed" in e.value.reasons[0]


def test_borrow_fee(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    broker.fill(acct.submit(sell("AAPL", 10)), 10, "200", clock(), commission="0")
    mgr.accrue_borrow(lambda s: D("0.036"))  # 2000 * 0.036 / 360 = 0.20
    assert mgr.snapshot("swing").borrow_fees == D("0.2000")
    assert acct.cash == D("11999.80")


def test_restore_rebuilds_identical_state(env):
    mgr, broker, clock, tmp = env
    a, b = mgr.account("swing"), mgr.account("port")
    broker.fill(a.submit(buy("AAPL", 10)), 10, "200", clock())
    oid = b.submit(sell("AAPL", 5, order_type=OrderType.LIMIT, limit_price=D("210")))
    broker.fill(oid, 2, "210", clock())
    broker.external["SPY"] = D("1")
    mgr.reconcile()
    mgr.accrue_borrow(lambda s: D("0.036"))

    mgr2 = AccountManager(FakeBroker(), AuditLog(tmp / "audit.jsonl", fsync=False),
                          HaltSwitch(tmp / "HALT"), PRICES.__getitem__, clock)
    assert mgr2.restore() > 0
    for bot in ("swing", "port"):
        assert mgr2.snapshot(bot) == mgr.snapshot(bot)
        assert [(o.order_id, o.status, o.filled_quantity) for o in mgr2.orders(bot)] == [
            (o.order_id, o.status, o.filled_quantity) for o in mgr.orders(bot)
        ]
    assert mgr2.halted_symbols() == mgr.halted_symbols()
    assert mgr2.account("swing").submit(buy("KO", 1)) == "swing-000003"  # sequence continues
