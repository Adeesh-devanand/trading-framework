#!/usr/bin/env python3
"""Phase 2 check: read-only connection to IB Gateway (paper) over the TWS API.

Run on the trading host as the trader user:
    python3 deploy/checks/check_gateway.py            # default 127.0.0.1:4002
    python3 deploy/checks/check_gateway.py --port 4002 --client-id 901

Places no orders (connects with readonly=True). Exits non-zero if any check fails.
Checks: paper-only accounts, account summary (in the account's base currency), positions, server time,
daily and 1-minute SPY history. The printed server version is the one negotiated with ib_async, which
caps it at its own maximum (178), so it does not show the gateway's own maximum; the NautilusTrader
adapter's connection is tested separately.
Account ids are masked in the output.
"""
import argparse
import sys

from ib_async import IB, Stock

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
        print(f"info server version negotiated with ib_async: {ib.client.serverVersion()}")

        accts = ib.managedAccounts()
        paper = bool(accts) and all(a.startswith("DU") for a in accts)
        print(f"{'ok  ' if paper else 'FAIL'} accounts {[mask(a) for a in accts]} paper-only={paper}")
        if not paper:
            failures.append("paper-only accounts")

        print(f"ok   server time {ib.reqCurrentTime().isoformat()}")

        summary = {v.tag: (v.value, v.currency) for v in ib.accountSummary() if v.currency not in ("", "BASE")}
        ok = "NetLiquidation" in summary
        print(f"{'ok  ' if ok else 'FAIL'} account summary")
        for tag in ("NetLiquidation", "TotalCashValue", "BuyingPower"):
            val, cur = summary.get(tag, (None, ""))
            print(f"     {tag} = {val} {cur}")
        if not ok:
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

        minute = ib.reqHistoricalData(spy, endDateTime="", durationStr="2 D", barSizeSetting="1 min",
                                      whatToShow="TRADES", useRTH=False)
        print(f"{'ok  ' if minute else 'FAIL'} SPY 1-min bars (last 2 days, incl. extended hours): {len(minute)}"
              + (f", {minute[0].date} to {minute[-1].date}" if minute else ""))
        if not minute:
            failures.append("1-minute history")
    finally:
        ib.disconnect()

    print("\nALL CHECKS PASSED" if not failures else f"\nFAILED: {', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
