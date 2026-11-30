"""Indicators for the r/RealDayTrading method, ported from the community scripts in the corpus.

Sources (all under /home/ec2-user/trading-knowledge-base/rdt/corpus/):
- RRS: u/HSeldon2020, "A New Measure of Relative Strength" (rp5rmx), and u/WorkPiece's
  ThinkScript/PineScript "Real Relative Strength Indicator" (rpi75s).
- RVol: u/HurlTeaInTheSea, "Time based relative volume" (ue4ujq), after StockBeep's definition.

Pure functions over lists of Bar, oldest first. Standard library only.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    _ET = None


@dataclass(frozen=True)
class Bar:
    t: int        # bar start, epoch milliseconds (IBKR history format)
    o: float
    h: float
    l: float
    c: float
    v: float


def et(bar: Bar) -> datetime:
    """Bar start time in New York time."""
    d = datetime.fromtimestamp(bar.t / 1000, tz=timezone.utc)
    return d.astimezone(_ET) if _ET else d


# ---------------------------------------------------------------- basics

def true_range(bars: Sequence[Bar]) -> List[float]:
    out = []
    for i, b in enumerate(bars):
        if i == 0:
            out.append(b.h - b.l)
        else:
            pc = bars[i - 1].c
            out.append(max(b.h - b.l, abs(b.h - pc), abs(b.l - pc)))
    return out


def rma(values: Sequence[float], n: int) -> List[Optional[float]]:
    """Wilder's moving average, seeded with the simple average of the first n values.

    Matches PineScript ta.rma / ta.atr. ThinkScript's WildersAverage seeds differently, so
    the first few dozen values differ slightly; they converge after that.
    """
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < n:
        return out
    avg = sum(values[:n]) / n
    out[n - 1] = avg
    for i in range(n, len(values)):
        avg = (avg * (n - 1) + values[i]) / n
        out[i] = avg
    return out


def atr(bars: Sequence[Bar], n: int) -> List[Optional[float]]:
    return rma(true_range(bars), n)


def ema(values: Sequence[float], n: int) -> List[Optional[float]]:
    """Exponential average seeded with the simple average of the first n values (Pine ta.ema)."""
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < n:
        return out
    k = 2 / (n + 1)
    avg = sum(values[:n]) / n
    out[n - 1] = avg
    for i in range(n, len(values)):
        avg = values[i] * k + avg * (1 - k)
        out[i] = avg
    return out


def sma(values: Sequence[Optional[float]], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    for i in range(n - 1, len(values)):
        window = values[i - n + 1:i + 1]
        if all(x is not None for x in window):
            out[i] = sum(window) / n
    return out


def session_vwap(bars: Sequence[Bar]) -> List[float]:
    """VWAP that resets each New York trading day, on typical price (h+l+c)/3."""
    out, day, pv, vol = [], None, 0.0, 0.0
    for b in bars:
        d = et(b).date()
        if d != day:
            day, pv, vol = d, 0.0, 0.0
        pv += (b.h + b.l + b.c) / 3 * b.v
        vol += b.v
        out.append(pv / vol if vol else b.c)
    return out


# ---------------------------------------------------------------- RRS

def rrs_value(stock_move: float, stock_atr: float, bench_move: float, bench_atr: float) -> float:
    """Real Relative Strength for one reading (rp5rmx):

    power index   = benchmark move / benchmark ATR
    expected move = power index * stock ATR
    RRS           = (stock move - expected move) / stock ATR
    """
    power = bench_move / bench_atr
    return (stock_move - power * stock_atr) / stock_atr


def align(a: Sequence[Bar], b: Sequence[Bar]):
    """Keep only bars whose timestamps appear in both series."""
    tb = {x.t: x for x in b}
    pairs = [(x, tb[x.t]) for x in a if x.t in tb]
    return [p[0] for p in pairs], [p[1] for p in pairs]


def rrs(stock: Sequence[Bar], bench: Sequence[Bar], length: int = 12) -> List[Optional[float]]:
    """Rolling RRS, as in u/WorkPiece's script (rpi75s):

    move = close - close[length];  ATR = Wilder ATR(length) of the PREVIOUS bar;
    RRS  = (move_stock - (move_bench / ATR_bench) * ATR_stock) / ATR_stock

    length 12 on 5-minute bars = one hour (the post's default). Hari suggests 5 on daily bars.
    Both series must be aligned on the same timestamps (use align()).
    """
    if [x.t for x in stock] != [x.t for x in bench]:
        raise ValueError("stock and benchmark bars are not aligned; call align() first")
    sa, ba = atr(stock, length), atr(bench, length)
    out: List[Optional[float]] = [None] * len(stock)
    for i in range(length, len(stock)):
        s_atr, b_atr = sa[i - 1], ba[i - 1]
        if not s_atr or not b_atr:
            continue
        out[i] = rrs_value(stock[i].c - stock[i - length].c, s_atr,
                           bench[i].c - bench[i - length].c, b_atr)
    return out


# ---------------------------------------------------------------- RVol

def rvol_time_of_day(bars: Sequence[Bar], days: int = 5) -> List[Optional[float]]:
    """Time-of-day relative volume (ue4ujq, after StockBeep):

    RVol = today's cumulative volume up to this bar
           / average, over the previous `days` sessions, of each session's cumulative volume
             up to the same time of day.

    Use regular-hours bars only. Returns None until `days` earlier sessions exist.
    """
    sessions: Dict = {}
    order = []
    for b in bars:
        d = et(b).date()
        if d not in sessions:
            sessions[d] = []
            order.append(d)
        sessions[d].append(b)

    def cum_at(session: List[Bar], tod) -> float:
        return sum(x.v for x in session if et(x).time() <= tod)

    out: List[Optional[float]] = []
    for idx, d in enumerate(order):
        prior = order[max(0, idx - days):idx]
        cum = 0.0
        for b in sessions[d]:
            cum += b.v
            if len(prior) < days:
                out.append(None)
                continue
            tod = et(b).time()
            avg = sum(cum_at(sessions[p], tod) for p in prior) / days
            out.append(cum / avg if avg > 0 else None)
    return out
