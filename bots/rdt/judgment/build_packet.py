"""Build the input packets for the judgment prompts from IBKR data, live or for a past moment.

    python3 -m judgment.build_packet market                      # now
    python3 -m judgment.build_packet market 2026-11-25T11:00      # a past moment (New York time)
    python3 -m judgment.build_packet story TSLA --sector XLY --market-feel mf.json [--as-of ...]
    python3 -m judgment.build_packet market --prompt               # print the full filled prompt

Only numbers computed from IBKR bars go in. Inputs with no source yet (headlines, economic and
earnings calendars) are listed under `not_connected`, so the LLM reports them as missing instead of
guessing.
"""

import argparse
import json
import os
from datetime import datetime
from typing import List, Optional

from rdt_bot import data
from rdt_bot.indicators import (Bar, align, atr, ema, et, rrs, rvol_time_of_day, session_vwap, sma, _ET)

HERE = os.path.dirname(os.path.abspath(__file__))
SECTORS = ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLRE", "XLC", "SMH"]
NOT_CONNECTED = ["news headlines", "economic calendar (FOMC, CPI, jobs)", "earnings calendar"]


M5_MS = 5 * 60 * 1000


def _cut(bars: List[Bar], as_of: Optional[datetime], bar_ms: int = 0) -> List[Bar]:
    """Bars known at as_of. A bar's t is its start, so it counts only once start + bar_ms <= as_of."""
    if as_of is None:
        return list(bars)
    ms = as_of.timestamp() * 1000
    return [b for b in bars if b.t + bar_ms <= ms]


def _r(x, p=2):
    return None if x is None else round(x, p)


def _last(xs):
    return next((x for x in reversed(xs) if x is not None), None)


def _daily(sym, as_of):
    d = _cut(data.history(sym, "1y", "1d"), as_of)
    ref = (as_of or datetime.now(_ET)).date()
    # Today's daily bar is still forming (and for a past moment it would leak the rest of that day),
    # so summarise completed days only.
    d_done = [b for b in d if et(b).date() < ref]
    c = [b.c for b in d_done]
    out = {
        "last_close": _r(c[-1]) if c else None,
        "prior_day": None if not d_done else {"open": d_done[-1].o, "high": d_done[-1].h,
                                              "low": d_done[-1].l, "close": d_done[-1].c},
        "ema8": _r(_last(ema(c, 8))), "ema21": _r(_last(ema(c, 21))),
        "sma50": _r(_last(sma(c, 50))), "sma100": _r(_last(sma(c, 100))), "sma200": _r(_last(sma(c, 200))),
        "atr14": _r(_last(atr(d_done, 14))),
        "high_52w": _r(max(b.h for b in d_done)) if d_done else None,
        "last_20_days": [{"date": et(b).strftime("%Y-%m-%d"), "o": b.o, "h": b.h, "l": b.l, "c": b.c,
                          "v": b.v} for b in d_done[-20:]],
    }
    return d_done, out


def _intraday(sym, as_of):
    m5 = _cut(data.history(sym, "10d", "5min"), as_of, M5_MS)
    if not m5:
        return [], {}
    day = et(m5[-1]).date()
    today = [b for b in m5 if et(b).date() == day]
    vw = session_vwap(m5)[-len(today):]
    e8 = ema([b.c for b in m5], 8)[-len(today):]
    rv = rvol_time_of_day(m5, 5)
    return m5, {
        "session_date": str(day),
        "last": today[-1].c,
        "open": today[0].o,
        "high_of_day": max(b.h for b in today), "low_of_day": min(b.l for b in today),
        "vwap": _r(vw[-1]), "ema8_m5": _r(e8[-1]),
        "rvol_time_of_day": _r(rv[-1]),
        "m5_bars_today": [{"t": et(b).strftime("%H:%M"), "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": b.v,
                           "vwap": _r(v), "ema8": _r(e)} for b, v, e in zip(today, vw, e8)],
    }


def _rrs_pair(sym, bench, as_of, m5_sym=None, m5_bench=None, d_sym=None, d_bench=None):
    out = {}
    if m5_sym and m5_bench:
        a, b = align(m5_sym, m5_bench)
        out["rrs_m5_1h"] = _r(_last(rrs(a, b, 12)))
    if d_sym and d_bench:
        a, b = align(d_sym, d_bench)
        out["rrs_d1_5d"] = _r(_last(rrs(a, b, 5)))
    return out


def market_packet(as_of: Optional[datetime] = None) -> dict:
    spy_d, spy_daily = _daily("SPY", as_of)
    spy_m5, spy_intra = _intraday("SPY", as_of)
    pkt = {"kind": "market_packet",
           "as_of": (as_of or datetime.now(_ET)).strftime("%Y-%m-%dT%H:%M ET"),
           "spy": {"daily": spy_daily, "intraday": spy_intra},
           "peers": {}, "sectors_vs_spy": {}, "not_connected": NOT_CONNECTED}
    if spy_intra and spy_daily.get("prior_day"):
        pc = spy_daily["prior_day"]["close"]
        pkt["spy"]["gap_pct"] = _r((spy_intra["open"] - pc) / pc * 100)
        first = spy_intra["m5_bars_today"][0]["t"] if spy_intra["m5_bars_today"] else None
        pkt["spy"]["minutes_since_open"] = None if not first else \
            (int(spy_intra["m5_bars_today"][-1]["t"][:2]) * 60 + int(spy_intra["m5_bars_today"][-1]["t"][3:]) + 5
             - (9 * 60 + 30))
    for sym in ["QQQ", "IWM"] + SECTORS:
        try:
            d, _ = _daily(sym, as_of)
            m5 = _cut(data.history(sym, "10d", "5min"), as_of, M5_MS)
            row = _rrs_pair(sym, "SPY", as_of, m5, spy_m5, d, spy_d)
            (pkt["peers"] if sym in ("QQQ", "IWM") else pkt["sectors_vs_spy"])[sym] = row
        except Exception as e:  # noqa: BLE001
            (pkt["peers"] if sym in ("QQQ", "IWM") else pkt["sectors_vs_spy"])[sym] = {"error": str(e)[:80]}
    return pkt


def story_packet(symbol: str, market_feel: dict, sector: Optional[str] = None,
                 as_of: Optional[datetime] = None, proposal: Optional[dict] = None) -> dict:
    spy_d, _ = _daily("SPY", as_of)
    spy_m5 = _cut(data.history("SPY", "10d", "5min"), as_of, M5_MS)
    d, daily = _daily(symbol, as_of)
    m5, intra = _intraday(symbol, as_of)
    pkt = {"kind": "story_packet", "symbol": symbol.upper(),
           "as_of": (as_of or datetime.now(_ET)).strftime("%Y-%m-%dT%H:%M ET"),
           "market_feel": market_feel,
           "stock": {"daily": daily, "intraday": intra,
                     "vs_spy": _rrs_pair(symbol, "SPY", as_of, m5, spy_m5, d, spy_d)},
           "screen_proposal": proposal, "not_connected": NOT_CONNECTED}
    if sector:
        sd, _ = _daily(sector, as_of)
        sm5 = _cut(data.history(sector, "10d", "5min"), as_of, M5_MS)
        pkt["sector"] = {"etf": sector, "vs_spy": _rrs_pair(sector, "SPY", as_of, sm5, spy_m5, sd, spy_d)}
        pkt["stock"]["vs_sector"] = _rrs_pair(symbol, sector, as_of, m5, sm5, d, sd)
    return pkt


def render(kind: str, packet: dict) -> str:
    name, card = ("prompt_market_feel.md", "cards_market.md") if kind == "market" else \
                 ("prompt_read_story.md", "cards_story.md")
    with open(os.path.join(HERE, name)) as f:
        prompt = f.read()
    with open(os.path.join(HERE, card)) as f:
        cards = f.read()
    key = "{{CARDS_MARKET}}" if kind == "market" else "{{CARDS_STORY}}"
    return prompt.replace(key, cards).replace("{{PACKET}}", "```json\n" + json.dumps(packet, indent=1) + "\n```")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["market", "story"])
    ap.add_argument("rest", nargs="*", help="story: SYMBOL; then optional as-of (YYYY-MM-DDTHH:MM, New York)")
    ap.add_argument("--sector")
    ap.add_argument("--market-feel", help="path to a market_feel JSON answer (story only)")
    ap.add_argument("--as-of")
    ap.add_argument("--prompt", action="store_true", help="print the filled prompt instead of the packet")
    a = ap.parse_args()
    rest = list(a.rest)
    as_of = a.as_of or (rest.pop() if rest and "T" in rest[-1] else None)
    as_of = datetime.strptime(as_of, "%Y-%m-%dT%H:%M").replace(tzinfo=_ET) if as_of else None
    if a.kind == "market":
        pkt = market_packet(as_of)
    else:
        if not rest:
            ap.error("story needs a SYMBOL")
        mf = json.load(open(a.market_feel)) if a.market_feel else {}
        pkt = story_packet(rest[0], mf, a.sector, as_of)
    print(render(a.kind, pkt) if a.prompt else json.dumps(pkt, indent=1))


if __name__ == "__main__":
    main()
