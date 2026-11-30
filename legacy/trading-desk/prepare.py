#!/usr/bin/env python3
"""Build the deterministic data packet for one ticker. No LLM is involved.

Usage: prepare.py TICKER [--out PATH]
Prints the packet path and a one-line summary. Exit 1 if IBKR price data is unavailable.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from desk import feeds, ibkr, indicators, memory  # noqa: E402
from desk.util import STATE, et_today, load_config, utc_now_iso  # noqa: E402


def entry_plan(ind, mult):
    """Deterministic entry levels from the 20-day high and the 20-day average, each with a 2xATR-style stop."""
    atr = ind["atr14"] or 0
    c, h20, s20 = ind["close"], ind["high_20d"], ind["sma20"]
    plan = []
    if s20:
        if c > s20:
            plan.append({"type": "pullback", "order": "buy limit", "price": round(s20, 2),
                         "rule": f"buy limit at the 20-day average ({s20:.2f})"})
        else:
            plan.append({"type": "pullback", "order": "buy after a close above", "price": round(s20, 2),
                         "rule": f"buy after a daily close back above the 20-day average ({s20:.2f})"})
    plan.append({"type": "breakout", "order": "buy after a close above", "price": round(h20, 2),
                 "rule": f"buy after a daily close above the 20-day high ({h20:.2f})"})
    for e in plan:
        e["stop"] = round(e["price"] - mult * atr, 2) if atr else None
        e["distance_from_close_atr"] = round((e["price"] - c) / atr, 2) if atr else None
    return plan


def sizing(cfg, ind, price, nav_cad, fx, current_pct, current_qty, next_earnings, today):
    """Deterministic trade sizing and risk gates. LLM steps choose an action and can scale the change
    by at most max_review_factor; code enforces the hard cap afterwards."""
    risk = cfg["risk"]
    cap = risk["max_position_pct"]
    max_factor = risk.get("max_review_factor", 1.5)
    gates = []
    stop_dist = risk["stop_atr_mult"] * (ind["atr14"] or 0)
    stop_pct = stop_dist / price if price else None
    if stop_pct:
        buy_pct = min(cap, risk["risk_per_trade_pct"] / stop_pct)
        basis = (f"risk {risk['risk_per_trade_pct'] * 100:.2f}% of NAV with a stop "
                 f"{risk['stop_atr_mult']}x ATR ({stop_pct * 100:.1f}%) below entry, "
                 f"capped at {cap * 100:.0f}% of NAV")
    else:
        buy_pct, basis = 0.0, "no ATR available, so no position can be sized"
    if ind["vol20_annualized"] and ind["vol20_annualized"] > risk["max_vol20"]:
        buy_pct /= 2
        max_factor = 1.0
        gates.append(f"20-day volatility {ind['vol20_annualized'] * 100:.0f}% exceeds "
                     f"{risk['max_vol20'] * 100:.0f}%: BUY size halved and no review upsizing")
    if next_earnings and next_earnings.get("date"):
        from datetime import date
        days = (date.fromisoformat(next_earnings["date"]) - today).days
        if 0 <= days <= risk["earnings_blackout_days"]:
            buy_pct = min(buy_pct, current_pct)
            gates.append(f"earnings in {days} days: no new buying before the report")
    elif next_earnings is None:
        gates.append("next earnings date unknown: earnings blackout not checked")
    if current_pct > cap:
        gates.append(f"current weight {current_pct * 100:.1f}% exceeds the {cap * 100:.0f}% cap: "
                     "trimmed to the cap regardless of the decision")
    return {
        "basis": basis,
        "gates": gates,
        "buy_target_pct": max(buy_pct, 0.0),
        "max_position_pct": cap,
        "max_review_factor": max_factor,
        "trim_keep": risk.get("trim_keep", {"high": 0.33, "medium": 0.5, "low": 0.67}),
        "current_pct": current_pct,
        "current_qty": current_qty,
        "stop_price": round(price - stop_dist, 2) if stop_dist else None,
        "entry_plan": entry_plan(ind, risk["stop_atr_mult"]),
        "price": price,
        "nav_cad": nav_cad,
        "usdcad": fx["rate"] if fx else None,
        "min_trade_pct": risk["min_trade_pct"],
        "long_only": True,
    }


def build(ticker, cfg):
    ticker = ticker.upper()
    today = et_today()
    gaps = []
    if not ibkr.authenticated():
        raise SystemExit("IBKR is not logged in; no packet built")

    conid = ibkr.us_conid(ticker)
    snap = ibkr.snapshot(conid)
    raw, meta = ibkr.history(conid, "1y", "1d")
    bars, dropped = ibkr.complete_bars(raw, snap)
    if dropped:
        gaps.append("today's bar dropped because the session is still trading")
    issues = indicators.validate_bars(bars)
    if len(bars) < 50:
        raise SystemExit(f"only {len(bars)} bars from IBKR; no packet built")
    ind = indicators.compute(bars)

    bench = cfg["benchmark"]
    bsnap = ibkr.snapshot(bench["conid"])
    braw, _ = ibkr.history(bench["conid"], "1y", "1d")
    bbars, _ = ibkr.complete_bars(braw, bsnap)
    bind = indicators.compute(bbars) if len(bbars) >= 70 else None
    rel = (ind["ret_3m"] - bind["ret_3m"]) if bind and ind["ret_3m"] is not None else None
    bench_close = None
    for b in reversed(bbars):
        if str(indicators.et_date_from_ms(b["t"])) == ind["last_date"]:
            bench_close = float(b["c"])
            break
    if bench_close is None:
        gaps.append("benchmark close for the same date not found")
    sig = indicators.signals(ind, rel)

    acct = ibkr.account()
    fx, g = feeds.usdcad()
    gaps += g
    nav = acct["net_liquidation"] or 0
    held = [p for p in acct["positions"] if p["conid"] == conid]
    current_value_usd = sum((p["market_value"] or 0) for p in held)
    current_qty = sum((p["quantity"] or 0) for p in held)
    current_pct = (current_value_usd * fx["rate"] / nav) if (fx and nav and current_value_usd) else 0.0
    if current_value_usd and not fx:
        gaps.append("held position could not be converted to CAD, so current weight is shown as 0")

    fund, g = feeds.sec_fundamentals(ticker, cfg.get("sec_user_agent"), price=ind["close"])
    gaps += g
    last_filing = (fund or {}).get("last_filing") or {}
    fh, g = feeds.finnhub(ticker, cfg, today, last_filing.get("filed"))
    gaps += g
    reddit, g = feeds.reddit_attention(ticker)
    gaps += g

    db = memory.connect()
    past = memory.history_for(db, ticker)
    card = memory.scorecard(db)

    next_earn = (fh or {}).get("next_earnings") if fh else None
    size = sizing(cfg, ind, ind["close"], nav, fx, current_pct, current_qty,
                  next_earn if fh else None, today)
    company = ((fh or {}).get("profile") or {}).get("name") or (fund or {}).get("company") or ticker

    return {
        "ticker": ticker,
        "company_name": company,
        "conid": conid,
        "built_at": utc_now_iso(),
        "as_of_date": ind["last_date"],
        "last_filing": last_filing or None,
        "next_earnings": next_earn,
        "price": {"close": ind["close"], "snapshot_last": snap.get("last"),
                  "snapshot_prior_close": snap.get("prior_close"), "currency": "USD",
                  "history_meta": meta},
        "technicals": ind,
        "technical_signals": sig,
        "relative_strength_3m": rel,
        "benchmark": {"symbol": bench["symbol"], "close": bench_close,
                      "ret_3m": bind["ret_3m"] if bind else None},
        "data_quality": issues,
        "account": {k: acct[k] for k in ("account_id", "account_type", "currency", "net_liquidation",
                                         "total_cash")} | {"positions": acct["positions"]},
        "fx": fx,
        "fundamentals": fund,
        "finnhub": fh,
        "reddit_attention": reddit,
        "memory": {"past_decisions": past, "scorecard": card},
        "sizing": size,
        "gaps": gaps,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ticker")
    ap.add_argument("--out")
    a = ap.parse_args()
    cfg = load_config()
    packet = build(a.ticker, cfg)
    out = a.out or os.path.join(STATE, "packets", f"{packet['ticker']}-{packet['as_of_date']}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump(packet, f, indent=1)
    t = packet["technical_signals"]
    print(json.dumps({"packet": out, "bytes": os.path.getsize(out), "as_of": packet["as_of_date"],
                      "close": packet["technicals"]["close"], "technical": t["stance"],
                      "score": t["score"], "data_quality": packet["data_quality"],
                      "gaps": packet["gaps"]}, indent=1))


if __name__ == "__main__":
    main()
