"""Slot order ids, the daily-loss circuit breaker and the money manager."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from framework.account import (
    AccountLimits,
    AccountManager,
    AuditLog,
    BotLimits,
    FakeBroker,
    ForexRequest,
    HaltSwitch,
    OrderRejected,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    parse_order_id,
)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)  # 10:00 New York

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


PRICES = {"SPY": D("700"), "AAPL": D("200"), "KO": D("60"), "USD.CAD": D("1.4")}


def limits(**kw):
    base = dict(
        max_order_notional=D("5000"), max_position_notional=D("6000"), max_gross_exposure=D("10000"),
        max_net_exposure=D("10000"), max_short_exposure=D("3000"), max_orders_per_day=50,
        max_open_orders=10,
    )
    base.update(kw)
    return BotLimits(**base)


def make(tmp_path, clock=None):
    clock = clock or Clock()
    broker = FakeBroker()
    mgr = AccountManager(
        broker, AuditLog(tmp_path / "audit.jsonl", fsync=False), HaltSwitch(tmp_path / "HALT"),
        PRICES.__getitem__, clock,
    )
    return mgr, broker, clock


@pytest.fixture
def env(tmp_path):
    mgr, broker, clock = make(tmp_path)
    mgr.add_bot("swing", D("10000"), limits(max_daily_loss=D("100")))
    mgr.add_bot("port", D("10000"), limits())
    return mgr, broker, clock, tmp_path


def buy(sym, qty, **kw):
    return OrderRequest(sym, Side.BUY, D(qty), **kw)


def sell(sym, qty, **kw):
    return OrderRequest(sym, Side.SELL, D(qty), **kw)


# --- slot ids ------------------------------------------------------------------------------------
def test_parse_order_id_forms():
    p = parse_order_id("swing-000007")
    assert (p.bot_id, p.slot, p.seq) == ("swing", None, 7)
    p = parse_order_id("rdt_5m-s12-000008")
    assert (p.bot_id, p.slot, p.seq) == ("rdt_5m", 12, 8)
    assert parse_order_id("a-s0-1").slot == 0


@pytest.mark.parametrize("bad", [
    "", "swing", "swing-", "-000001", "Swing-000001", "swing-s-000001", "swing-s1", "swing-s01-000001",
    "swing-s-1-000001", "swing-s1-000001-2", "swing--000001", "swing-1a", "sw-ing-000001",
    "swing-s1-s2-000001", "swing-000001\n", "1swing-000001",
])
def test_parse_order_id_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_order_id(bad)


def test_slot_order_ids_and_ownership(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    a = acct.submit(buy("KO", 1), slot=3)
    b = acct.submit(buy("KO", 1))
    assert (a, b) == ("swing-s3-000001", "swing-000002")
    assert broker.orders[a].client_order_id == a  # orderRef sent to the broker
    assert mgr.owner_of(a) == "swing"
    assert mgr.orders("swing")[0].slot == 3 and mgr.orders("swing")[1].slot is None
    broker.fill(a, 1, "60", clock())
    assert acct.positions["KO"].quantity == 1
    assert mgr.snapshot("port").positions == {}


@pytest.mark.parametrize("slot", [-1, 1.5, "2", True])
def test_bad_slot_refused(env, slot):
    mgr, *_ = env
    with pytest.raises(ValueError):
        mgr.account("swing").submit(buy("KO", 1), slot=slot)
    assert mgr.orders("swing") == []


# --- circuit breaker -----------------------------------------------------------------------------
def test_bot_trip_on_mark_update_refuses_new_orders_cancel_allowed(env):
    mgr, broker, clock, tmp = env
    acct = mgr.account("swing")
    oid = acct.submit(buy("AAPL", 10))
    broker.fill(oid, 10, "200", clock(), commission="1")
    resting = acct.submit(buy("KO", 1, order_type=OrderType.LIMIT, limit_price=D("50")))
    mgr.update_marks({"AAPL": D("195")})  # -50 -1 commission
    assert mgr.breaker_status()["bots"] == {}
    mgr.update_marks({"AAPL": D("188")})  # -120 -1
    assert "swing" in mgr.breaker_status()["bots"]
    assert mgr.day_pnl("swing") == D("-121")
    with pytest.raises(OrderRejected) as e:
        acct.submit(buy("KO", 1))
    assert any("breaker" in r for r in e.value.reasons)
    mgr.account("port").submit(buy("KO", 1))  # other bots unaffected
    assert not (tmp / "HALT").exists()
    acct.cancel(resting)  # cancels always go through
    broker.confirm_cancel(resting)
    assert mgr.orders("swing")[-1].status is OrderStatus.CANCELLED


def test_bot_trip_on_fill_lists_losing_fills(env):
    mgr, broker, clock, _ = env
    acct = mgr.account("swing")
    o1 = acct.submit(buy("AAPL", 10))
    broker.fill(o1, 10, "200", clock(), commission="0")
    o2 = acct.submit(sell("AAPL", 10))
    broker.fill(o2, 10, "188", clock(), commission="0")  # realizes -120
    trip = mgr.breaker_status()["bots"]["swing"]
    assert trip["scope"] == "bot" and D(trip["day_pnl"]) == D("-120")
    assert [f["order_id"] for f in trip["losing_fills"]] == [o2]
    assert trip["day"] == "2026-12-01"
    assert any(r["kind"] == "breaker_trip" for r in mgr.audit.read())


def test_account_trip_sets_halt(tmp_path):
    mgr, broker, clock = make(tmp_path)
    mgr.add_bot("a", D("10000"), limits())
    mgr.add_bot("b", D("10000"), limits())
    mgr.set_account_limits(AccountLimits(max_daily_loss=D("150")))
    oa = mgr.account("a").submit(buy("AAPL", 10))
    ob = mgr.account("b").submit(buy("AAPL", 10))
    broker.fill(oa, 10, "200", clock(), commission="0")
    broker.fill(ob, 10, "200", clock(), commission="0")
    mgr.update_marks({"AAPL": D("194")})  # -60 each: -120 total
    assert not (tmp_path / "HALT").exists()
    mgr.update_marks({"AAPL": D("192")})  # -80 each: -160 total, neither bot has its own limit
    assert (tmp_path / "HALT").exists()
    assert mgr.breaker_status()["account"]["scope"] == "account"
    assert mgr.breaker_status()["bots"] == {}
    with pytest.raises(OrderRejected):
        mgr.account("a").submit(buy("KO", 1))
    cancel_me = oa  # fully filled: cancel is a no-op but must not raise
    mgr.account("a").cancel(cancel_me)


def test_new_day_does_not_clear_trip_and_human_clear_works(env):
    mgr, broker, clock, tmp = env
    acct = mgr.account("swing")
    o = acct.submit(buy("AAPL", 10))
    broker.fill(o, 10, "200", clock(), commission="0")
    mgr.update_marks({"AAPL": D("180")})
    assert "swing" in mgr.breaker_status()["bots"]
    clock.advance(days=1)
    mgr.update_marks({"AAPL": D("180")})
    assert "swing" in mgr.breaker_status()["bots"]
    assert mgr.day_pnl("swing") == 0  # new day baseline, but still tripped
    with pytest.raises(OrderRejected):
        acct.submit(buy("KO", 1))
    assert not hasattr(acct, "clear_breaker")
    with pytest.raises(ValueError):
        mgr.clear_breaker("", "x", "swing")
    mgr.clear_breaker("adeesh", "stale data fixed", "swing")
    assert mgr.breaker_status()["bots"] == {}
    acct.submit(buy("KO", 1))


def test_clear_account_breaker_removes_halt(tmp_path):
    mgr, broker, clock = make(tmp_path)
    mgr.add_bot("a", D("10000"), limits())
    mgr.set_account_limits(AccountLimits(max_daily_loss=D("50")))
    o = mgr.account("a").submit(buy("AAPL", 10))
    broker.fill(o, 10, "200", clock(), commission="0")
    mgr.update_marks({"AAPL": D("190")})
    assert (tmp_path / "HALT").exists()
    mgr.clear_breaker("adeesh", "reviewed")
    assert not (tmp_path / "HALT").exists()
    mgr.account("a").submit(buy("KO", 1))
    mgr.update_marks({"AAPL": D("190")})  # same loss does not re-trip: day P&L re-based on clear
    assert mgr.breaker_status()["account"] is None


def test_day_pnl_adjusts_for_allocation_changes(env):
    mgr, *_ = env
    money = mgr.account("money")
    money.deposit("USD", D("1000"))
    money.move_cash("swing", D("1000"))
    assert mgr.day_pnl("swing") == 0
    assert mgr.breaker_status()["bots"] == {}


# --- money manager -------------------------------------------------------------------------------
def test_money_id_reserved(env):
    mgr, *_ = env
    with pytest.raises(ValueError):
        mgr.add_bot("money", D("1"), limits())


def test_allocation_deposit_withdrawal(env):
    mgr, *_ = env
    money = mgr.account("money")
    money.deposit("USD", D("3000"))
    assert mgr.pool("USD") == 3000
    money.move_cash("swing", D("2000"))
    snap = mgr.snapshot("swing")
    assert (snap.cash, snap.allocated, mgr.pool("USD")) == (D("12000"), D("12000"), D("1000"))
    money.move_cash("swing", D("-500"))
    assert (mgr.snapshot("swing").cash, mgr.pool("USD")) == (D("11500"), D("1500"))
    money.withdraw("USD", D("1500"))
    assert mgr.pool("USD") == 0
    with pytest.raises(OrderRejected):
        money.withdraw("USD", D("1"))
    with pytest.raises(OrderRejected):
        money.move_cash("swing", D("1"))  # pool empty
    with pytest.raises(OrderRejected):
        money.move_cash("swing", D("-99999"))  # more than the bot holds


def test_forex_fill_books_pool(env):
    mgr, broker, clock, _ = env
    money = mgr.account("money")
    money.deposit("CAD", D("10000"))
    oid = money.place_forex(ForexRequest(Side.BUY, D("1000")))
    assert oid == "money-000001"
    bo = broker.orders[oid]
    assert (bo.symbol, bo.sec_type, bo.currency) == ("USD.CAD", "CASH", "CAD")
    broker.fill(oid, 1000, "1.38", clock(), commission="2")
    assert mgr.pool("USD") == 1000
    assert mgr.pool("CAD") == D("10000") - D("1380") - D("2")
    sid = money.place_forex(ForexRequest(Side.SELL, D("400"), OrderType.LIMIT, D("1.40")))
    broker.fill(sid, 400, "1.40", clock(), commission="1")
    assert mgr.pool("USD") == 600
    assert mgr.pool("CAD") == D("10000") - D("1382") + D("560") - D("1")
    assert mgr.reconcile() == {}  # USD.CAD is not a bot position
    with pytest.raises(OrderRejected):
        money.place_forex(ForexRequest(Side.SELL, D("601")))  # pool has 600 USD
    with pytest.raises(OrderRejected):
        money.place_forex(ForexRequest(Side.BUY, D("100000")))


def test_forex_stops_on_halt(env):
    mgr, _, _, tmp = env
    money = mgr.account("money")
    money.deposit("CAD", D("5000"))
    (tmp / "HALT").write_text("x")
    with pytest.raises(OrderRejected):
        money.place_forex(ForexRequest(Side.BUY, D("100")))


def test_non_money_caller_refused_for_every_money_action(env):
    mgr, broker, clock, _ = env
    mgr.account("money").deposit("USD", D("100"))
    bot = mgr.account("swing")
    actions = [
        lambda: bot.deposit("USD", D("1")),
        lambda: bot.withdraw("USD", D("1")),
        lambda: bot.move_cash("swing", D("1")),
        lambda: bot.place_forex(ForexRequest(Side.BUY, D("100"))),
        lambda: bot.block_entries("nope"),
        lambda: bot.unblock_entries(),
    ]
    for act in actions:
        with pytest.raises(OrderRejected) as e:
            act()
        assert "reserved for the money manager" in e.value.reasons[0]
    assert (mgr.pool("USD"), mgr.snapshot("swing").cash, mgr.entries_blocked()) == (D("100"), D("10000"), None)
    assert not broker.orders
    assert sum(1 for r in mgr.audit.read() if r["kind"] == "refused") == len(actions)
    with pytest.raises(KeyError):  # money is not a trading sub-account
        mgr.account("money").submit(buy("KO", 1))


def test_entries_blocked_refuses_increases_allows_reductions(env):
    mgr, broker, clock, tmp = env
    swing, money = mgr.account("swing"), mgr.account("money")
    o = swing.submit(buy("AAPL", 10))
    broker.fill(o, 10, "200", clock(), commission="0")
    money.block_entries("excess liquidity thin")
    assert mgr.entries_blocked() == "excess liquidity thin"
    for req in (buy("AAPL", 1), buy("KO", 1), sell("KO", 1), sell("AAPL", 11)):
        with pytest.raises(OrderRejected) as e:
            swing.submit(req)
        assert "entries are blocked" in " ".join(e.value.reasons)
    r1 = swing.submit(sell("AAPL", 4))
    with pytest.raises(OrderRejected):  # 4 pending + 7 would flip the position
        swing.submit(sell("AAPL", 7))
    swing.submit(sell("AAPL", 6))
    broker.fill(r1, 4, "200", clock(), commission="0")
    (tmp / "HALT").write_text("x")
    with pytest.raises(OrderRejected):  # HALT still stops reductions
        swing.submit(sell("AAPL", 1))
    (tmp / "HALT").unlink()
    money.unblock_entries()
    swing.submit(buy("AAPL", 1))


def test_opposite_directions_same_symbol_allowed(env):
    mgr, broker, clock, _ = env
    a = mgr.account("swing").submit(buy("AAPL", 5))
    b = mgr.account("port").submit(sell("AAPL", 5))  # port: max_short 3000, AAPL shortable (no list)
    broker.fill(a, 5, "200", clock())
    broker.fill(b, 5, "200", clock())
    assert mgr.snapshot("swing").positions["AAPL"].quantity == 5
    assert mgr.snapshot("port").positions["AAPL"].quantity == -5
    assert mgr.reconcile() == {}


# --- restart replay ------------------------------------------------------------------------------
def _state(mgr):
    return (
        {b: mgr.snapshot(b) for b in ("a", "b")},
        {b: [(o.order_id, o.status, o.filled_quantity) for o in mgr.orders(b)] for b in ("a", "b", "money")},
        {c: mgr.pool(c) for c in ("USD", "CAD")},
        mgr.entries_blocked(), mgr.breaker_status(), dict(mgr._marks),
        {b: mgr.day_pnl(b) for b in ("a", "b")}, mgr._account_limits, mgr._limits,
        dict(mgr._base), dict(mgr._adj), dict(mgr._day),
    )


def test_restart_replay_rebuilds_identical_state(tmp_path):
    mgr, broker, clock = make(tmp_path)
    mgr.add_bot("a", D("10000"), limits(max_daily_loss=D("100")))
    mgr.add_bot("b", D("10000"), limits())
    mgr.set_account_limits(AccountLimits(max_daily_loss=D("500")))
    money = mgr.account("money")
    money.deposit("CAD", D("20000"))
    money.deposit("USD", D("5000"))
    money.move_cash("a", D("1000"))
    money.withdraw("USD", D("100"))
    fx = money.place_forex(ForexRequest(Side.BUY, D("2000")))
    broker.fill(fx, 2000, "1.39", clock(), commission="3")
    with pytest.raises(OrderRejected):
        mgr.account("b").deposit("USD", D("1"))
    sa = mgr.account("a").submit(buy("AAPL", 10), slot=4)
    broker.fill(sa, 10, "200", clock(), commission="1")
    sb = mgr.account("b").submit(sell("AAPL", 3))
    broker.fill(sb, 3, "200", clock(), commission="1")
    money.block_entries("thin margin")
    with pytest.raises(OrderRejected):
        mgr.account("a").submit(buy("KO", 1))
    mgr.update_marks({"AAPL": D("185")})  # trips bot a (-150 -1)
    assert "a" in mgr.breaker_status()["bots"]
    clock.advance(days=1)
    mgr.update_marks({"AAPL": D("186")})
    mgr.clear_breaker("adeesh", "ok", "a")
    mgr.update_marks({"AAPL": D("187")})
    before = _state(mgr)

    mgr2, _, _ = make(tmp_path, clock)
    n = mgr2.restore()
    assert n == mgr2.audit.seq
    assert _state(mgr2) == before
    assert mgr2.account("a").submit(sell("AAPL", 1)) is not None  # reduce-only still allowed after replay
    kinds = {r["kind"] for r in mgr.audit.read()}
    assert {"marks", "deposit", "withdrawal", "allocation_change", "entries_blocked", "breaker_trip",
            "breaker_clear", "account_limits", "refused"} <= kinds
