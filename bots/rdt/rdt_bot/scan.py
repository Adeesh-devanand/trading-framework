"""Print the current RRS, RVol and VWAP position for some tickers.

    python3 -m rdt_bot.scan AAPL NVDA XLK --vs SPY

Read-only: uses the local IBKR data broker. 5-minute RRS uses length 12 (one hour), daily RRS
uses length 5 (Hari's suggestion in rp5rmx). RVol is time-of-day over 5 days.
"""

import argparse

from . import data
from .indicators import align, rrs, rvol_time_of_day, session_vwap


def last(xs):
    return next((x for x in reversed(xs) if x is not None), None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="+")
    ap.add_argument("--vs", default="SPY")
    a = ap.parse_args()
    bench5 = data.history(a.vs, "10d", "5min")
    bench1 = data.history(a.vs, "3m", "1d")
    print(f"{'sym':6} {'RRS 5m':>7} {'RRS D1':>7} {'RVol':>6} {'last':>9} {'VWAP':>9}  vs {a.vs}")
    for sym in a.symbols:
        try:
            s5, b5 = align(data.history(sym, "10d", "5min"), bench5)
            s1, b1 = align(data.history(sym, "3m", "1d"), bench1)
            r5, r1 = last(rrs(s5, b5, 12)), last(rrs(s1, b1, 5))
            rv, vw = last(rvol_time_of_day(s5, 5)), session_vwap(s5)[-1]
            f = lambda x, p=2: "n/a" if x is None else f"{x:.{p}f}"
            print(f"{sym:6} {f(r5):>7} {f(r1):>7} {f(rv):>6} {s5[-1].c:>9.2f} {vw:>9.2f}")
        except Exception as e:  # noqa: BLE001
            print(f"{sym:6} error: {e}")


if __name__ == "__main__":
    main()
