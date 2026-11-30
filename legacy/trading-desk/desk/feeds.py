"""Structured data feeds. Each fetcher returns (data, gaps) and never raises for a missing source.

Sources:
  SEC EDGAR companyfacts   fundamentals (free, needs a contact User-Agent)
  Finnhub                  news, insider transactions and sentiment, analyst recommendation
                           trends, earnings calendar and surprises, basic metrics (free key)
  ApeWisdom                Reddit mention counts (attention, not sentiment; free, no key)
  Bank of Canada Valet     USD/CAD daily rate (free, no key)
"""

import os
import re
import urllib.error
from datetime import date, timedelta

from .util import get_json, parse_date

# ---------------------------------------------------------------- SEC EDGAR

_REVENUE = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"]
_DURATION = {
    "revenue": _REVENUE,
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
}
_INSTANT = {
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "securities_current": ["MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "securities_noncurrent": ["MarketableSecuritiesNoncurrent", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent"],
    "long_term_debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
    "commercial_paper": ["CommercialPaper"],
    "equity": ["StockholdersEquity"],
}


def _cik(ticker, ua):
    table = get_json("https://www.sec.gov/files/company_tickers.json",
                     headers={"User-Agent": ua}, ttl=7 * 86400)
    for row in table.values():
        if row["ticker"].upper() == ticker.upper():
            return f"{int(row['cik_str']):010d}", row["title"]
    return None, None


def _entries(facts, names, unit):
    gaap = facts.get("facts", {}).get("us-gaap", {})
    for name in names:
        units = gaap.get(name, {}).get("units", {})
        if unit in units:
            return name, units[unit]
    return None, []


def _periods(entries):
    """Unique (start, end) periods from 10-Q/10-K filings, keeping the latest filing."""
    best = {}
    for e in entries:
        if e.get("form") not in ("10-Q", "10-K", "10-Q/A", "10-K/A") or "start" not in e:
            continue
        key = (e["start"], e["end"])
        if key not in best or e["filed"] > best[key]["filed"]:
            best[key] = e
    out = []
    for (s, e_), v in best.items():
        days = (parse_date(e_) - parse_date(s)).days
        out.append({"start": s, "end": e_, "days": days, "val": v["val"]})
    return out


def _quarters(entries, derive_q4=True):
    periods = _periods(entries)
    q = {p["end"]: p for p in periods if 80 <= p["days"] <= 100}
    if derive_q4:
        for a in [p for p in periods if 350 <= p["days"] <= 380]:
            inside = [p for p in q.values() if p["start"] >= a["start"] and p["end"] <= a["end"]]
            if len(inside) == 3 and a["end"] not in q:
                q[a["end"]] = {"start": max(p["end"] for p in inside), "end": a["end"], "days": 91,
                               "val": a["val"] - sum(p["val"] for p in inside), "derived": True}
    return [q[k] for k in sorted(q)]


def _annuals(entries):
    return sorted([p for p in _periods(entries) if 350 <= p["days"] <= 380], key=lambda p: p["end"])


def _latest_instant(entries):
    best = None
    for e in entries:
        if e.get("form") in ("10-Q", "10-K", "10-Q/A", "10-K/A") and "start" not in e:
            if best is None or (e["end"], e["filed"]) > (best["end"], best["filed"]):
                best = e
    return best


def sec_fundamentals(ticker, ua, price=None):
    gaps = []
    if not ua:
        return None, ["SEC User-Agent not configured"]
    try:
        cik, title = _cik(ticker, ua)
        if not cik:
            return None, [f"{ticker} not found in the SEC ticker list"]
        facts = get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                         headers={"User-Agent": ua}, ttl=86400, timeout=60)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, [f"SEC request failed: {e}"]

    used, last_filed = {}, {}
    quarterly, annual = {}, {}
    for key, names in _DURATION.items():
        unit = "USD/shares" if key == "eps_diluted" else "USD"
        name, ents = _entries(facts, names, unit)
        if not name:
            gaps.append(f"SEC: no {key} concept")
            continue
        used[key] = name
        for e in ents:
            if e.get("form") in ("10-Q", "10-K") and e.get("filed"):
                f_ = e["filed"]
                if f_ > last_filed.get("filed", "") or (f_ == last_filed.get("filed") and e["end"] > last_filed["period_end"]):
                    last_filed = {"form": e["form"], "filed": f_, "period_end": e["end"]}
        # Cash-flow items are reported year-to-date in 10-Qs, so only annuals are reliable.
        if key in ("operating_cash_flow", "capex", "buybacks"):
            annual[key] = [{"end": p["end"], "val": p["val"]} for p in _annuals(ents)[-3:]]
        else:
            # EPS cannot be summed across quarters reliably (share counts change), so no derived Q4.
            quarterly[key] = [{"end": p["end"], "val": p["val"], "derived": p.get("derived", False)}
                              for p in _quarters(ents, derive_q4=key != "eps_diluted")[-8:]]
            annual[key] = [{"end": p["end"], "val": p["val"]} for p in _annuals(ents)[-3:]]

    balance = {}
    for key, names in _INSTANT.items():
        name, ents = _entries(facts, names, "USD")
        latest = _latest_instant(ents) if name else None
        if latest:
            balance[key] = {"end": latest["end"], "val": latest["val"]}
    shares = None
    dei = facts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding", {})
    sh_entries = dei.get("units", {}).get("shares", [])
    if sh_entries:
        s = max(sh_entries, key=lambda e: (e["end"], e["filed"]))
        shares = {"end": s["end"], "val": s["val"]}

    derived = {}
    rev = quarterly.get("revenue", [])
    if len(rev) >= 5:
        derived["revenue_yoy_latest_q"] = rev[-1]["val"] / rev[-5]["val"] - 1
    for key, label in (("gross_profit", "gross_margin"), ("operating_income", "operating_margin"),
                       ("net_income", "net_margin")):
        num = quarterly.get(key, [])
        if rev and num and num[-1]["end"] == rev[-1]["end"]:
            derived[f"{label}_latest_q"] = num[-1]["val"] / rev[-1]["val"]
        if len(rev) >= 5 and len(num) >= 5 and num[-5]["end"] == rev[-5]["end"]:
            derived[f"{label}_year_ago_q"] = num[-5]["val"] / rev[-5]["val"]
    eps_a = annual.get("eps_diluted", [])
    if price and eps_a:
        derived["pe_last_fiscal_year"] = price / eps_a[-1]["val"]
    if price and shares:
        derived["market_cap"] = price * shares["val"]
    cash_like = sum(balance[k]["val"] for k in ("cash", "securities_current", "securities_noncurrent")
                    if k in balance)
    debt = sum(balance[k]["val"] for k in ("long_term_debt", "commercial_paper") if k in balance)
    if cash_like or debt:
        derived["net_cash"] = cash_like - debt
    ocf, capex = annual.get("operating_cash_flow", []), annual.get("capex", [])
    if ocf and capex and ocf[-1]["end"] == capex[-1]["end"]:
        derived["free_cash_flow_last_fy"] = ocf[-1]["val"] - capex[-1]["val"]
        if derived.get("market_cap"):
            derived["fcf_yield"] = derived["free_cash_flow_last_fy"] / derived["market_cap"]
    if any(q.get("derived") for q in rev):
        gaps.append("SEC: fiscal Q4 quarterly values are derived as annual minus the three reported quarters")

    # Per-quarter derived series, so no LLM has to do arithmetic. Year-over-year comparisons only:
    # sequential changes mislead for seasonal businesses.
    by_end = {k: {r["end"]: r for r in quarterly.get(k, [])} for k in
              ("revenue", "gross_profit", "operating_income", "net_income")}
    series = []
    for i, r in enumerate(rev):
        row = {"end": r["end"], "revenue": r["val"], "derived": bool(r.get("derived"))}
        for key, label in (("gross_profit", "gross_margin"), ("operating_income", "operating_margin"),
                           ("net_income", "net_margin")):
            v = by_end[key].get(r["end"])
            row[label] = v["val"] / r["val"] if v else None
        if i >= 4:
            prev = rev[i - 4]
            row["revenue_yoy"] = r["val"] / prev["val"] - 1
            prev_row = series[i - 4]
            for label in ("gross_margin", "operating_margin", "net_margin"):
                if row[label] is not None and prev_row.get(label) is not None:
                    row[label + "_yoy_change_pts"] = (row[label] - prev_row[label]) * 100
        series.append(row)
    annual_rev = annual.get("revenue", [])
    annual_gp = {r["end"]: r["val"] for r in annual.get("gross_profit", [])}
    annual_oi = {r["end"]: r["val"] for r in annual.get("operating_income", [])}
    fy = []
    for i, r in enumerate(annual_rev):
        row = {"end": r["end"], "revenue": r["val"],
               "gross_margin": annual_gp.get(r["end"], 0) / r["val"] if r["end"] in annual_gp else None,
               "operating_margin": annual_oi.get(r["end"], 0) / r["val"] if r["end"] in annual_oi else None}
        if i >= 1:
            row["revenue_growth"] = r["val"] / annual_rev[i - 1]["val"] - 1
        fy.append(row)

    return {"source": f"SEC EDGAR companyfacts, CIK {cik} ({title})", "company": title,
            "last_filing": last_filed or None, "quarterly": quarterly,
            "annual": annual, "balance_sheet": balance, "shares_outstanding": shares,
            "derived": derived, "quarterly_series": series, "fiscal_years": fy, "concepts": used}, gaps


# ---------------------------------------------------------------- Finnhub

_SUFFIXES = {"inc", "inc.", "incorporated", "corp", "corp.", "corporation", "co", "co.", "company", "ltd",
             "ltd.", "limited", "plc", "llc", "lp", "l.p.", "sa", "s.a.", "nv", "n.v.", "ag", "se", "holdings",
             "holding", "group", "class", "a", "b", "c", "the", "&", "and", "trust", "adr", "ads"}
_GENERIC = {"general", "american", "united", "first", "national", "international", "global", "bank", "energy",
            "digital", "advanced", "applied", "capital", "financial", "technologies", "technology", "systems",
            "industries", "international", "health", "healthcare", "pharmaceuticals", "resources", "royal",
            "new", "north", "south", "west", "east", "western", "eastern", "southern", "northern", "pacific",
            "atlantic", "standard", "public", "service", "services", "communications", "entertainment",
            "brands", "products", "solutions", "software", "partners", "realty", "properties", "motors"}


def relevance_patterns(ticker, company_name):
    """Regexes that identify an article about this company. Built from the ticker and the company's
    legal name, never from a per-company list.

    - the core name with legal suffixes removed ("Coca-Cola Co" -> "Coca-Cola")
    - its first word, if that word is distinctive ("Meta Platforms" -> "Meta"; "General Motors" -> none)
    - the ticker as $TICK, (TICK) or EXCHANGE:TICK, and bare TICK only for tickers of 4+ letters,
      since short tickers collide with ordinary words (F, ON, ALL, IT)
    """
    pats = []
    t = re.escape(ticker.upper())
    pats.append(re.compile(rf"(\${t}\b|\({t}\)|\b(?:NASDAQ|NYSE|NYSEARCA|AMEX|NYSEAMERICAN)\s*:\s*{t}\b)"))
    if len(ticker) >= 4:
        pats.append(re.compile(rf"\b{t}\b"))
    if company_name:
        words = [w for w in re.split(r"[\s,]+", company_name.strip()) if w]
        while words and words[-1].lower() in _SUFFIXES:
            words.pop()
        while words and words[0].lower() == "the":
            words.pop(0)
        if words:
            core = " ".join(words)
            pats.append(re.compile(rf"\b{re.escape(core)}\b", re.I))
            first = words[0].strip(".")
            if len(words) > 1 and len(first) >= 4 and first.lower() not in _GENERIC:
                pats.append(re.compile(rf"\b{re.escape(first)}\b", re.I))
    return pats

def _finnhub_key(cfg):
    path = cfg.get("finnhub_key_file")
    env = os.environ.get("FINNHUB_API_KEY")
    if env:
        return env.strip()
    if path and os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    return None


def _fh(path, key, ttl, **params):
    from urllib.parse import urlencode
    params["token"] = key
    return get_json(f"https://finnhub.io/api/v1/{path}?{urlencode(params)}", ttl=ttl)


_REPORT_WORDS = re.compile(r"\b(earnings|results|guidance|outlook|forecast|quarter|quarterly|revenue|sales|eps|"
                           r"profit|beats?|miss(es)?|raises?|cuts?|dividend|buyback|margin)\b", re.I)


def finnhub(ticker, cfg, today, last_filed=None):
    key = _finnhub_key(cfg)
    if not key:
        return None, ["Finnhub key not configured: no news, insider, analyst-trend or earnings-calendar data"]
    out, gaps = {"source": "Finnhub"}, []
    recent_from = today - timedelta(days=cfg.get("news_days", 14))

    def safe(label, fn):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            gaps.append(f"Finnhub {label}: HTTP {e.code}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            gaps.append(f"Finnhub {label}: {e}")
        return None

    profile = safe("profile", lambda: _fh("stock/profile2", key, 7 * 86400, symbol=ticker)) or {}
    out["profile"] = {k: profile.get(k) for k in ("name", "finnhubIndustry", "country", "exchange")}

    # Two news pools: the last `news_days`, and the days around the company's latest periodic
    # filing (SEC), which is when results and guidance were published. Fetched separately so a
    # busy recent feed cannot crowd the results coverage out.
    report_from = report_to = None
    fetches = [(recent_from, today)]
    if last_filed:
        lf = parse_date(last_filed)
        report_from, report_to = lf - timedelta(days=10), lf + timedelta(days=3)
        if report_from < recent_from:
            fetches.append((report_from, min(report_to, recent_from - timedelta(days=1))))
    raw = []
    for frm, to in fetches:
        got = safe("news", lambda: _fh("company-news", key, 3600, symbol=ticker,
                                       **{"from": frm.isoformat(), "to": to.isoformat()}))
        raw += got or []
    if raw or fetches:
        # Keep items that name the company or its ticker. Patterns come from the company profile,
        # so this works for any ticker without per-company configuration.
        patterns = relevance_patterns(ticker, profile.get("name"))
        seen, report_pool, recent_pool, dropped = set(), [], [], 0
        for n in sorted(raw, key=lambda x: -x.get("datetime", 0)):
            h = (n.get("headline") or "").strip()
            if not h or h.lower() in seen:
                continue
            seen.add(h.lower())
            text = h + " " + (n.get("summary") or "")
            if not any(p.search(text) for p in patterns):
                dropped += 1
                continue
            d = date.fromtimestamp(n["datetime"])
            in_report = report_from is not None and report_from <= d <= report_to
            item = {"date": d.isoformat(), "source": n.get("source"), "headline": h,
                    "summary": (n.get("summary") or "")[:300], "url": n.get("url"),
                    "window": "latest_report" if in_report else "recent"}
            (report_pool if in_report else recent_pool).append(item)
        # Results-related headlines first within the report pool, each group newest first.
        report_pool = sorted([i for i in report_pool if _REPORT_WORDS.search(i["headline"])],
                             key=lambda i: i["date"], reverse=True) + \
            sorted([i for i in report_pool if not _REPORT_WORDS.search(i["headline"])],
                   key=lambda i: i["date"], reverse=True)
        cap = cfg.get("max_headlines", 20)
        take_report = min(len(report_pool), cap // 2) if report_pool else 0
        take_recent = min(len(recent_pool), cap - take_report)
        take_report = min(len(report_pool), cap - take_recent)
        out["news"] = recent_pool[:take_recent] + report_pool[:take_report]
        out["news_windows"] = {"recent": [recent_from.isoformat(), today.isoformat()],
                               "latest_report": ([report_from.isoformat(), report_to.isoformat()]
                                                 if report_from else None),
                               "latest_filing_date": last_filed}
        out["news_count_total"] = len(recent_pool) + len(report_pool)
        out["news_dropped_unrelated"] = dropped
        out["news_match_terms"] = [p.pattern for p in patterns]
        if last_filed and not report_pool:
            gaps.append(f"Finnhub: no company-specific news around the latest filing ({last_filed})")

    tx = safe("insider transactions", lambda: _fh("stock/insider-transactions", key, 86400, symbol=ticker))
    if tx is not None:
        cutoff = (today - timedelta(days=90)).isoformat()
        buys = sells = 0.0
        nb = ns = 0
        for t in tx.get("data", []):
            if (t.get("transactionDate") or "") < cutoff:
                continue
            value = abs(t.get("change") or 0) * (t.get("transactionPrice") or 0)
            if t.get("transactionCode") == "P":
                buys, nb = buys + value, nb + 1
            elif t.get("transactionCode") == "S":
                sells, ns = sells + value, ns + 1
        out["insider_90d"] = {"open_market_buys": nb, "buy_value_usd": round(buys),
                              "open_market_sells": ns, "sell_value_usd": round(sells),
                              "note": "codes P and S only; grants, exercises and gifts excluded"}

    ms = safe("insider sentiment", lambda: _fh("stock/insider-sentiment", key, 86400, symbol=ticker,
                                                  **{"from": (today - timedelta(days=180)).isoformat(),
                                                     "to": today.isoformat()}))
    if ms is not None:
        out["insider_mspr_monthly"] = [{"month": f"{d['year']}-{d['month']:02d}", "mspr": d.get("mspr")}
                                       for d in ms.get("data", [])][-6:]

    rec = safe("recommendation trends", lambda: _fh("stock/recommendation", key, 86400, symbol=ticker))
    if rec is not None:
        out["recommendation_trends"] = [{k: r.get(k) for k in ("period", "strongBuy", "buy", "hold", "sell", "strongSell")}
                                        for r in rec[:4]]

    cal = safe("earnings calendar", lambda: _fh("calendar/earnings", key, 86400, symbol=ticker,
                                                 **{"from": today.isoformat(),
                                                    "to": (today + timedelta(days=120)).isoformat()}))
    if cal is not None:
        upcoming = sorted(cal.get("earningsCalendar", []), key=lambda e: e.get("date", ""))
        out["next_earnings"] = ({k: upcoming[0].get(k) for k in ("date", "hour", "epsEstimate", "revenueEstimate")}
                                if upcoming else None)

    surp = safe("earnings surprises", lambda: _fh("stock/earnings", key, 86400, symbol=ticker))
    if surp is not None:
        out["earnings_surprises"] = [{k: s.get(k) for k in ("period", "actual", "estimate", "surprisePercent")}
                                     for s in surp[:4]]

    met = safe("basic metrics", lambda: _fh("stock/metric", key, 86400, symbol=ticker, metric="all"))
    if met is not None:
        m = met.get("metric", {})
        keep = ["peTTM", "peExclExtraTTM", "psTTM", "pbQuarterly", "grossMarginTTM", "operatingMarginTTM",
                "netProfitMarginTTM", "revenueGrowthTTMYoy", "epsGrowthTTMYoy", "roeTTM", "beta",
                "currentDividendYieldTTM"]
        out["metrics"] = {k: m.get(k) for k in keep if m.get(k) is not None}
    return out, gaps


# ---------------------------------------------------------------- ApeWisdom (Reddit attention)

def reddit_attention(ticker):
    try:
        for page in range(1, 9):
            d = get_json(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}", ttl=3600)
            for r in d.get("results", []):
                if r.get("ticker", "").upper() == ticker.upper():
                    return {"source": "ApeWisdom (Reddit mention counts, last 24h)",
                            "rank": r.get("rank"), "rank_24h_ago": r.get("rank_24h_ago"),
                            "mentions": r.get("mentions"), "mentions_24h_ago": r.get("mentions_24h_ago"),
                            "upvotes": r.get("upvotes"),
                            "note": "measures attention, not whether posts are positive or negative"}, []
            if page >= int(d.get("pages") or 1):
                break
        return None, [f"{ticker} not in ApeWisdom's ranked list (low Reddit attention)"]
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, [f"ApeWisdom request failed: {e}"]


# ---------------------------------------------------------------- FX

def usdcad():
    try:
        d = get_json("https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json?recent=1", ttl=6 * 3600)
        obs = d["observations"][-1]
        return {"rate": float(obs["FXUSDCAD"]["v"]), "date": obs["d"],
                "source": "Bank of Canada daily average USD/CAD"}, []
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError) as e:
        return None, [f"USD/CAD rate unavailable: {e}"]
