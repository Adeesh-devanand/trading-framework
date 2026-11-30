"""Check an LLM judgment answer against the fixed output format and the prompts' hard rules.

validate_market_feel(obj) / validate_read_story(obj, packet) return a list of problems (empty = ok).
A bot must treat any problem as "no decision": never act on an answer that fails validation.
"""

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))


def card_ids(kind):
    with open(os.path.join(HERE, f"cards_{kind}.md")) as f:
        return set(re.findall(r"(?m)^## (J[MS]-\S+)", f.read()))


def _enum(errs, obj, key, allowed, where):
    if obj.get(key) not in allowed:
        errs.append(f"{where}.{key} must be one of {sorted(allowed)}, got {obj.get(key)!r}")


def _num_or_none(errs, v, where):
    if v is not None and not isinstance(v, (int, float)):
        errs.append(f"{where} must be a number or null")


def _common(errs, obj, kind, ids):
    if obj.get("kind") != kind:
        errs.append(f"kind must be {kind!r}")
    c = obj.get("confidence")
    if not isinstance(c, int) or not 1 <= c <= 5:
        errs.append("confidence must be an integer 1-5")
    story = obj.get("story")
    if not isinstance(story, str) or not story.strip():
        errs.append("story is required")
    elif len(re.findall(r"[.!?](\s|$)", story.strip())) > 3:
        errs.append("story is longer than 3 sentences")
    cited = obj.get("rules_cited")
    if not isinstance(cited, list) or not cited:
        errs.append("rules_cited must list at least one card")
    else:
        for r in cited:
            if not isinstance(r, dict) or r.get("id") not in ids:
                errs.append(f"unknown card id in rules_cited: {r.get('id') if isinstance(r, dict) else r!r}")
    for k in ("risk_flags", "missing_inputs"):
        if not isinstance(obj.get(k), list):
            errs.append(f"{k} must be a list")
    inv = obj.get("invalidation")
    if not isinstance(inv, dict):
        errs.append("invalidation is required")
    else:
        _num_or_none(errs, inv.get("price"), "invalidation.price")
        if inv.get("direction") not in ("above", "below", None):
            errs.append("invalidation.direction must be above or below")


def validate_market_feel(obj):
    errs = []
    if not isinstance(obj, dict):
        return ["answer is not a JSON object"]
    _common(errs, obj, "market_feel", card_ids("market"))
    d = obj.get("decision") or {}
    _enum(errs, d, "bias", {"long", "short", "neutral"}, "decision")
    _enum(errs, d, "trade_today", {"yes", "reduce", "stand_aside"}, "decision")
    _enum(errs, d, "regime", {"trend_up", "trend_down", "range", "chop", "event_wait"}, "decision")
    _enum(errs, d, "style", {"day", "swing", "day_and_swing", "none"}, "decision")
    _enum(errs, d, "targets", {"let_run", "passive"}, "decision")
    if d.get("bias") == "neutral" and d.get("trade_today") == "yes" and obj.get("confidence", 0) > 2:
        errs.append("neutral bias with trade_today=yes needs confidence <= 2")
    if d.get("regime") in ("chop", "event_wait") and d.get("trade_today") == "yes":
        errs.append(f"regime {d.get('regime')} with trade_today=yes breaks the chop/event rule")
    if not isinstance(obj.get("key_levels"), list):
        errs.append("key_levels must be a list")
    return errs


def validate_read_story(obj, packet):
    errs = []
    if not isinstance(obj, dict):
        return ["answer is not a JSON object"]
    _common(errs, obj, "read_story", card_ids("story") | card_ids("market"))
    d = obj.get("decision") or {}
    _enum(errs, d, "action", {"take", "wait", "pass"}, "decision")
    _enum(errs, d, "direction", {"long", "short"}, "decision")
    _enum(errs, obj, "why_moving", {"news", "sector", "earnings", "none_visible", "unclear"}, "")
    r = obj.get("rank")
    if not isinstance(r, int) or not 1 <= r <= 5:
        errs.append("rank must be an integer 1-5")
    if obj.get("symbol") != packet.get("symbol"):
        errs.append("symbol does not match the packet")
    for k in ("entry", "stop", "target"):
        _num_or_none(errs, d.get(k), f"decision.{k}")
    action = d.get("action")
    if action == "pass" and any(d.get(k) is not None for k in ("entry", "stop", "target")):
        errs.append("a pass must have null entry, stop and target")
    if action == "wait" and not (isinstance(d.get("wait_for"), str) and d["wait_for"].strip()):
        errs.append("a wait must name its wait_for condition")
    if action == "take":
        e, s, t = d.get("entry"), d.get("stop"), d.get("target")
        if None in (e, s, t):
            errs.append("a take needs entry, stop and target")
        elif d.get("direction") == "long" and not s < e < t:
            errs.append("long take needs stop < entry < target")
        elif d.get("direction") == "short" and not t < e < s:
            errs.append("short take needs target < entry < stop")
    mf = (packet.get("market_feel") or {}).get("decision") or {}
    if mf.get("trade_today") == "stand_aside" and action != "pass":
        errs.append("market_feel says stand_aside, so the action must be pass")
    against = (mf.get("bias") == "long" and d.get("direction") == "short") or \
              (mf.get("bias") == "short" and d.get("direction") == "long")
    if against and action != "pass":
        cited = " ".join((x.get("how", "") + " " + x.get("id", "")) for x in obj.get("rules_cited") or []
                         if isinstance(x, dict))
        if obj.get("confidence", 5) > 2:
            errs.append("trading against the market read needs confidence <= 2")
        if not re.search(r"against", cited, re.I):
            errs.append("trading against the market read must cite the trade-against-the-market card")
    return errs
