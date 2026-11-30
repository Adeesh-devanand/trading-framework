"""Technical indicators and rule-based technical signals. Pure functions, no I/O."""

from .util import et_date_from_ms


def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def ema_series(xs, n):
    k = 2.0 / (n + 1)
    out, e = [], None
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def rsi(c, n=14):
    if len(c) <= n:
        return None
    gains = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    losses = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(h, l, c, n=14):
    trs = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    if len(trs) < n:
        return None
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def realized_vol(c, n=20):
    if len(c) <= n:
        return None
    r = [c[i] / c[i - 1] - 1 for i in range(len(c) - n, len(c))]
    m = sum(r) / n
    return (sum((x - m) ** 2 for x in r) / (n - 1)) ** 0.5 * 252 ** 0.5


def ret(c, n):
    return c[-1] / c[-1 - n] - 1 if len(c) > n else None


def validate_bars(bars):
    issues = []
    t = [b["t"] for b in bars]
    if any(t[i] <= t[i - 1] for i in range(1, len(t))):
        issues.append("bar timestamps are not strictly increasing")
    for b in bars:
        if not (b["l"] <= min(b["o"], b["c"]) and b["h"] >= max(b["o"], b["c"]) and b["c"] > 0):
            issues.append(f"inconsistent OHLC on bar {et_date_from_ms(b['t'])}")
            break
    if len(bars) < 200:
        issues.append(f"only {len(bars)} bars; the 200-day average needs 200")
    return issues


def compute(bars):
    c = [float(b["c"]) for b in bars]
    h = [float(b["h"]) for b in bars]
    lo = [float(b["l"]) for b in bars]
    v = [float(b["v"]) for b in bars]
    macd = [a - b for a, b in zip(ema_series(c, 12), ema_series(c, 26))]
    sig = ema_series(macd, 9)
    hist = [a - b for a, b in zip(macd, sig)]
    avg5, avg50 = sma(v, 5), sma(v, 50)
    return {
        "bars": len(bars),
        "first_date": str(et_date_from_ms(bars[0]["t"])),
        "last_date": str(et_date_from_ms(bars[-1]["t"])),
        "close": c[-1],
        "sma20": sma(c, 20), "sma50": sma(c, 50), "sma200": sma(c, 200),
        "sma50_20_bars_ago": sma(c[:-20], 50) if len(c) >= 70 else None,
        "rsi14": rsi(c),
        "macd": macd[-1], "macd_signal": sig[-1], "macd_hist": hist[-1],
        "macd_hist_5_bars_ago": hist[-6] if len(hist) >= 6 else None,
        "atr14": atr(h, lo, c),
        "vol20_annualized": realized_vol(c),
        "ret_1m": ret(c, 21), "ret_3m": ret(c, 63), "ret_6m": ret(c, 126),
        "high_52w": max(h[-252:]), "low_52w": min(lo[-252:]),
        "high_20d": max(h[-20:]), "low_20d": min(lo[-20:]),
        "high_60d": max(h[-60:]), "low_60d": min(lo[-60:]),
        "volume_ratio_5d_50d": (avg5 / avg50) if avg5 and avg50 else None,
    }


def signals(ind, rel_strength_3m=None):
    """Rule-based technical read. Each rule adds or subtracts from a score."""
    score, flags = 0.0, []
    c, s50, s200 = ind["close"], ind["sma50"], ind["sma200"]

    def rule(cond, pts, yes, no):
        nonlocal score
        if cond is None:
            return
        score += pts if cond else -pts
        flags.append(yes if cond else no)

    rule(s200 is not None and c > s200 if s200 else None, 1.0,
         "close above SMA200 (long-term uptrend)", "close below SMA200 (long-term downtrend)")
    rule(s50 > s200 if s50 and s200 else None, 1.0,
         "SMA50 above SMA200", "SMA50 below SMA200")
    rule(c > s50 if s50 else None, 0.5, "close above SMA50", "close below SMA50")
    if ind["sma50_20_bars_ago"] and s50:
        rule(s50 > ind["sma50_20_bars_ago"], 0.5, "SMA50 rising", "SMA50 falling")
    r = ind["rsi14"]
    if r is not None:
        if r >= 70:
            flags.append(f"RSI {r:.1f}: overbought")
            score -= 0.5
        elif r <= 30:
            flags.append(f"RSI {r:.1f}: oversold")
            score += 0.5
        else:
            rule(r >= 50, 0.5, f"RSI {r:.1f}: positive momentum", f"RSI {r:.1f}: negative momentum")
    rule(ind["macd_hist"] > 0, 0.5, "MACD histogram positive", "MACD histogram negative")
    if rel_strength_3m is not None:
        rule(rel_strength_3m > 0, 0.5,
             f"outperformed the benchmark by {rel_strength_3m * 100:.1f} pts over 3 months",
             f"underperformed the benchmark by {-rel_strength_3m * 100:.1f} pts over 3 months")
    if s200 and c / s200 - 1 > 0.15:
        flags.append(f"extended: {(c / s200 - 1) * 100:.1f}% above SMA200")
    dist_high = c / ind["high_52w"] - 1
    flags.append(f"{dist_high * 100:.1f}% from the 52-week high")
    stance = "bullish" if score >= 2 else ("bearish" if score <= -2 else "neutral")
    return {"stance": stance, "score": round(score, 2),
            "confidence": round(min(0.8, 0.4 + abs(score) * 0.08), 2), "flags": flags}
