#!/usr/bin/env python3
"""Phase 2 check: read-only connection to IB Gateway (paper) over the TWS API.

Run on the trading host as the trader user:
    python3 deploy/checks/check_gateway.py            # default 127.0.0.1:4002
    python3 deploy/checks/check_gateway.py --port 4002 --client-id 901

Places no orders (connects with readonly=True). Exits non-zero if any check fails.
Checks: server version (the NautilusTrader IB adapter needs protocol 213+), paper-only accounts,
account summary, positions, server time, daily and 1-minute SPY history.
Account ids are masked in the output.
"""
import argparse
import sys

from ib_async import IB, Stock

NAUTILUS_MIN_SERVER_VERSION = 213


def mask(acct: str) -> str:
    return acct[:3] + "*" * max(0, len(acct) - 5) + acct[-2:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4002)
    ap.add_argument("--client-id", type=int, default=901)
    args = ap.parse_args()

    ib = IB()
    failures = []
    try:
        ib.connect(args.host, args.port, clientId=args.client_id, readonly=True, timeout=20)
    except Exception as exc:
        print(f"FAIL connect {args.host}:{args.port}: {type(exc).__name__}: {exc}")
        return 1

    try:
        sv = ib.client.serverVersion()
        ok = sv >= NAUTILUS_MIN_SERVER_VERSION
        print(f"{'ok  ' if ok else 'FAIL'} server version {sv} (NautilusTrader needs {NAUTILUS_MIN_SERVER_VERSION}+)")
        if not ok:
            failures.append("server version")

        accts = ib.managedAccounts()
        paper = bool(accts) and all(a.startswith("DU") for a in accts)
        print(f"{'ok  ' if paper else 'FAIL'} accounts {[mask(a) for a in accts]} paper-only={paper}")
        if not paper:
            failures.append("paper-only accounts")

        print(f"ok   server time {ib.reqCurrentTime().isoformat()}")

        summary = {v.tag: v.value for v in ib.accountSummary() if v.currency in ("USD", "BASE", "")}
        for tag in ("NetLiquidation", "TotalCashValue", "BuyingPower"):
            print(f"     {tag} = {summary.get(tag)}")
        if "NetLiquidation" not in summary:
            failures.append("account summary")

        pos = ib.positions()
        print(f"ok   positions: {len(pos)}")
        for p in pos[:10]:
            print(f"     {p.contract.symbol} {p.position} @ {p.avgCost:.2f}")

        spy = Stock("SPY", "SMART", "USD")
        ib.qualifyContracts(spy)
        daily = ib.reqHistoricalData(spy, endDateTime="", durationStr="10 D", barSizeSetting="1 day",
                                     whatToShow="TRADES", useRTH=True)
        print(f"{'ok  ' if daily else 'FAIL'} SPY daily bars: {len(daily)}"
              + (f", last {daily[-1].date} close {daily[-1].close}" if daily else ""))
        if not daily:
            failures.append("daily history")

        minute = ib.reqHistoricalData(spy, endDateTime="", durationStr="1 D", barSizeSetting="1 min",
                                      whatToShow="TRADES", useRTH=False)
        print(f"{'ok  ' if minute else 'FAIL'} SPY 1-min bars (last session, incl. extended hours): {len(minute)}")
        if not minute:
            failures.append("1-minute history")
    finally:
        ib.disconnect()

    print("\nALL CHECKS PASSED" if not failures else f"\nFAILED: {', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
