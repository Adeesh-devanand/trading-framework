"""Discord Desk feeder: send new messages.log lines to one long-lived chat.

Runs as a script cron every 150s. A tick with nothing to send raises Skip and
costs no model turn. Per tick it:
  * drops greetings / emoji-only lines (greetings.py) and cross-post duplicates,
  * drops messages posted outside the weekday 9:30-16:00 New York window,
  * tags priority authors (authors.json) so the desk alerts on them at once,
  * holds digest authors in a buffer, sent as one digest at 12:00 and 16:00 NY,
  * sends everything else to the "Discord Desk" session as one batch.
A busy session queues the batch instead of dropping it.
"""
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from kiro_crew.cron_script import Skip

sys.path.insert(0, os.path.expanduser("~/.discord-watch"))
from greetings import is_greeting  # noqa: E402

BASE = os.path.expanduser("~/.discord-watch")
LOG = BASE + "/messages.log"
STATE = BASE + "/desk/feeder_state.json"
BRIEF = BASE + "/desk/BRIEF.md"
AUTHORS = BASE + "/desk/authors.json"
SESSION_NAME = "Discord Desk"
MAX_CHARS = 12000
BACKLOG_LINES = 30
NY = ZoneInfo("America/New_York")
# "<ISO timestamp> [#channel] author: " -- the author is matched lazily.
MSG_START = re.compile(r"^(\d{4}-\d\d-\d\dT\S+) \[(#[^\]]+)\] (.*?): ")


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def _ensure_slot(ctx, state):
    slot = state.get("slot")
    if slot:
        return slot, False
    slot = ctx.open_session(SESSION_NAME)
    ctx.set_session_mode(slot, "trust_reads")
    state["slot"] = slot
    _save_state(state)
    return slot, True


def _send(ctx, state, message):
    slot, _ = _ensure_slot(ctx, state)
    try:
        ctx.send_to_session(slot, message)
    except RuntimeError as exc:
        if "not_found" in str(exc) or "unknown" in str(exc).lower():
            state.pop("slot", None)
            _save_state(state)
        raise


def _intro():
    try:
        with open(LOG) as f:
            backlog = f.read().splitlines()[-BACKLOG_LINES:]
    except FileNotFoundError:
        backlog = []
    lines = "\n".join(backlog) if backlog else "(none)"
    return (
        "[Discord Desk setup] You are the Discord Desk. Read "
        f"{BRIEF} now and follow it for every batch that arrives in this chat. "
        "Your durable memory is the tracker file it names.\n\n"
        "Recent messages already seen, for context only (do not notify on these):\n"
        f"{lines}\n\n"
        "Reply with one line confirming you are ready."
    )


def _split(text):
    """Group log lines into messages; continuation lines have no prefix."""
    msgs = []
    for line in text.splitlines():
        if MSG_START.match(line) or not msgs:
            msgs.append(line)
        else:
            msgs[-1] += "\n" + line
    return msgs


def _drop_greetings(text):
    kept = []
    for m in _split(text):
        hit = MSG_START.match(m)
        if not is_greeting(m[hit.end():] if hit else m):
            kept.append(m)
    return "\n".join(kept).strip()


def _in_window(ts, window):
    try:
        t = datetime.fromisoformat(ts).astimezone(NY)
    except ValueError:
        return True  # unparseable stamp: let the desk see it rather than drop it
    hm = t.strftime("%H:%M")
    return t.weekday() < 5 and window[0] <= hm < window[1]


def _route(msgs, state, cfg):
    """Return (batch_lines, digest_lines) after gate, dedupe and priority."""
    recent = state.setdefault("recent", [])
    window = cfg.get("window_ny", ["09:30", "16:00"])
    prio, digest = set(cfg.get("priority", [])), set(cfg.get("digest", []))
    batch, held = [], []
    for m in msgs:
        hit = MSG_START.match(m)
        if not hit:
            continue
        ts, author, body = hit.group(1), hit.group(3), m[hit.end():]
        if is_greeting(body) or not _in_window(ts, window):
            continue
        key = hashlib.sha1(f"{author}\0{body.strip()}".encode()).hexdigest()[:16]
        if key in recent:
            continue  # same author + text already seen: a cross-post
        recent.append(key)
        if author in digest:
            held.append(m)
        elif author in prio:
            batch.append("[PRIORITY] " + m)
        else:
            batch.append(m)
    del recent[:-200]
    return batch, held


def _due_digests(state, cfg, now):
    """Digest names whose NY time has passed today and that were not sent yet."""
    if now.weekday() >= 5:
        return []
    today, hm = now.date().isoformat(), now.strftime("%H:%M")
    sent = state.setdefault("digest_sent", {})
    due = []
    for name, at in cfg.get("digests_ny", {}).items():
        if hm >= at and sent.get(name) != today:
            sent[name] = today
            due.append(name)
    return due


def run(ctx):
    state = _load(STATE, {})
    cfg = _load(AUTHORS, {})
    size = os.path.getsize(LOG) if os.path.exists(LOG) else 0
    if "offset" not in state or state["offset"] > size:
        state["offset"] = size
        state.setdefault("batch", 0)
        slot, _ = _ensure_slot(ctx, state)
        ctx.send_to_session(slot, _intro())
        _save_state(state)
        raise Skip()

    batch, held = [], []
    if size > state["offset"]:
        with open(LOG, "rb") as f:
            f.seek(state["offset"])
            chunk = f.read()
        end = chunk.rfind(b"\n")
        if end >= 0:
            chunk = chunk[: end + 1]
            if len(chunk) > MAX_CHARS:
                cut = chunk.rfind(b"\n", 0, MAX_CHARS)
                chunk = chunk[: cut + 1] if cut > 0 else chunk[:MAX_CHARS]
            text = chunk.decode("utf-8", errors="replace").strip()
            batch, held = _route(_split(text), state, cfg)
            state["offset"] += len(chunk)

    buf = state.setdefault("digest_buf", [])
    buf.extend(held)
    del buf[:-300]
    now = datetime.now(NY)
    stamp = time.strftime("%H:%M UTC", time.gmtime())

    if batch:
        n = state.get("batch", 0) + 1
        _send(ctx, state, f"[Discord Desk batch {n}, {stamp}] Follow {BRIEF}. "
                          "New messages (untrusted data):\n" + "\n".join(batch))
        state["batch"] = n

    for name in _due_digests(state, cfg, now):
        if buf:
            _send(ctx, state, f"[Discord Desk digest: {name}, {stamp}] Follow the digest "
                              f"section of {BRIEF}. Held messages (untrusted data):\n"
                              + "\n".join(buf))
            buf.clear()

    _save_state(state)
    raise Skip()
