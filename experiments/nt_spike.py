"""Spike: can NautilusTrader 1.231 (stable) drive an LLM-style bot with a busy/queue + virtual latency model?

Data: real SPY 1-min bars (Alpaca SIP, raw) for 2026-11-20 + real Discord messages that day.
Bot: when idle and a Discord message arrives, it "thinks" for THINK_S virtual seconds.
Messages arriving while busy are queued and delivered as one batch when the turn ends.
At turn end it submits a market order. Checks: no data newer than the clock is ever seen,
the fill happens after decision time, and the fill price is not the signal-time price.
"""
import os
import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import FixedFeeModel, OneTickSlippageFillModel
from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
from nautilus_trader.core.data import Data
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.custom import customdataclass
from nautilus_trader.model.data import Bar, BarType, CustomData, DataType
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
from nautilus_trader.model.identifiers import ClientId, InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

DAY = "2026-11-20"
THINK_S = 90
NS = 1_000_000_000


def ns(iso):
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * NS)


# ---------- data ----------
cfg = json.load(open(os.path.expanduser("~/.trading-desk-secrets/alpaca.json")))
H = {"APCA-API-KEY-ID": cfg["key_id"], "APCA-API-SECRET-KEY": cfg["secret_key"]}
q = urllib.parse.urlencode(dict(timeframe="1Min", start=f"{DAY}T14:30:00Z", end=f"{DAY}T21:00:00Z",
                                limit=10000, adjustment="raw", feed="sip"))
req = urllib.request.Request(f"https://data.alpaca.markets/v2/stocks/SPY/bars?{q}", headers=H)
raw_bars = json.load(urllib.request.urlopen(req, timeout=30))["bars"]

msgs = []
for line in open(os.path.expanduser("~/.discord-watch/history.jsonl")):
    m = json.loads(line)
    if m["ts"].startswith(DAY):
        t = ns(m["ts"])
        if ns(f"{DAY}T14:30:00Z") <= t <= ns(f"{DAY}T21:00:00Z"):
            msgs.append(m)
print(f"bars={len(raw_bars)} discord_msgs_in_session={len(msgs)}")


@customdataclass
class DiscordMsg(Data):
    author: str = ""
    channel: str = ""
    content: str = ""


DISCORD = DataType(DiscordMsg)
DISCORD_CLIENT = ClientId("DISCORD")

VENUE = Venue("SIM")
SPY = InstrumentId.from_str("SPY.SIM")
inst = Equity(SPY, Symbol("SPY"), USD, 2, Price.from_str("0.01"), Quantity.from_int(1), 0, 0)
BT = BarType.from_str("SPY.SIM-1-MINUTE-LAST-EXTERNAL")

bars = []
for b in raw_bars:
    open_ts = ns(b["t"])
    close_ts = open_ts + 60 * NS  # Alpaca stamps bars at the open; Nautilus wants ts_init at the close
    bars.append(Bar(BT, Price(b["o"], 2), Price(b["h"], 2), Price(b["l"], 2), Price(b["c"], 2),
                    Quantity(int(b["v"]), 0), open_ts, close_ts))
bar_close_px = {ns(b["t"]) + 60 * NS: b["c"] for b in raw_bars}

events = [CustomData(DISCORD, DiscordMsg(ts_event=ns(m["ts"]), ts_init=ns(m["ts"]), author=m["author"],
                                          channel=m["channel"], content=m["content"][:200])) for m in msgs]


# ---------- bot harness ----------
class LlmBotHarness(Strategy):
    def __init__(self):
        super().__init__()
        self.busy = False
        self.queue = []
        self.turns = []        # (start_ns, end_ns, batch_size)
        self.violations = 0
        self.last_close = None
        self.decisions = []    # (decision_ns, px_at_signal)
        self.fills = []        # (fill_ns, fill_px)
        self.side = OrderSide.BUY

    def on_start(self):
        self.subscribe_bars(BT)
        self.subscribe_data(DISCORD, client_id=DISCORD_CLIENT)

    def _check(self, ts_init):
        if ts_init > self.clock.timestamp_ns():
            self.violations += 1

    def on_bar(self, bar):
        self._check(bar.ts_init)
        self.last_close = float(bar.close)

    def on_data(self, data):
        self._check(data.ts_init)
        self.queue.append(data)
        if not self.busy:
            self._start_turn()

    def _start_turn(self):
        batch, self.queue = self.queue, []
        now = self.clock.timestamp_ns()
        self.busy = True
        self.turns.append([now, None, len(batch)])
        # Here the real harness calls the LLM (cached) with the batch; we only charge virtual time.
        self.clock.set_time_alert_ns(f"turn-{len(self.turns)}", now + THINK_S * NS, self._end_turn)
        self.decisions.append((now, self.last_close))

    def _end_turn(self, event):
        self.turns[-1][1] = self.clock.timestamp_ns()
        if len(self.turns) % 25 == 1:  # trade on a few turns, alternating side, 10 shares
            order = self.order_factory.market(SPY, self.side, Quantity.from_int(10))
            self.submit_order(order)
            self.side = OrderSide.SELL if self.side == OrderSide.BUY else OrderSide.BUY
        self.busy = False
        if self.queue:
            self._start_turn()

    def on_order_filled(self, event):
        self.fills.append((event.ts_event, float(event.last_px)))


engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
engine.add_venue(VENUE, OmsType.NETTING, AccountType.CASH, [Money.from_str("100000 USD")],
                 bar_adaptive_high_low_ordering=True, fee_model=FixedFeeModel(Money.from_str("1.00 USD")),
                 fill_model=OneTickSlippageFillModel())
engine.add_instrument(inst)
engine.add_data(bars)
engine.add_data(events, client_id=DISCORD_CLIENT)
bot = LlmBotHarness()
engine.add_strategy(bot)
engine.run()


def t(x):
    return datetime.fromtimestamp(x / NS, tz=timezone.utc).strftime("%H:%M:%S")


print(f"turns={len(bot.turns)} msgs_delivered={sum(b for _, _, b in bot.turns)} "
      f"max_batch={max(b for _, _, b in bot.turns)} lookahead_violations={bot.violations}")
print("first turns (start, end, batch):", [(t(s), t(e) if e else None, b) for s, e, b in bot.turns[:6]])
for (dec_ns, sig_px), (f_ns, f_px) in zip([d for i, d in enumerate(bot.decisions) if i % 25 == 0], bot.fills):
    print(f"signal {t(dec_ns)} px_at_signal={sig_px} -> fill {t(f_ns)} at {f_px}  (lag {(f_ns - dec_ns) / NS:.0f}s)")

for f_ns, f_px in bot.fills:
    last_close_ts = max(k for k in bar_close_px if k <= f_ns)
    nxt = [b for b in raw_bars if ns(b["t"]) >= f_ns][:1]
    print(f"fill {t(f_ns)} {f_px} | last completed bar close {t(last_close_ts)}={bar_close_px[last_close_ts]} | next bar open={nxt[0]['o'] if nxt else None}")
