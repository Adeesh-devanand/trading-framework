#!/usr/bin/env python3
"""Read-only one-year backfill: parent channels (continuing from history.jsonl)
plus their public threads. Same honest User-Agent as poller.py. Requests are
4-9 s apart with a 30-90 s break every 25-35 requests; 429 waits retry_after+30.
Resumable through backfill2_state.json. Stops on 401/403.
"""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.expanduser("~/.discord-watch")
API = "https://discord.com/api/v9"
USER_AGENT = "discord-watch/0.1 (personal read-only poller)"
OUT = f"{BASE}/history.jsonl"
STATE = f"{BASE}/backfill2_state.json"
CUTOFF = datetime.now(timezone.utc) - timedelta(days=365)
CUTOFF_MS = int(CUTOFF.timestamp() * 1000)
MAX_THREADS = 400
EPOCH = 1420070400000
n_req = 0
next_break = random.randint(25, 35)


def sf_ms(sid):
    return (int(sid) >> 22) + EPOCH


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def get(path, token):
    global n_req, next_break
    if n_req:
        if n_req >= next_break:
            time.sleep(random.uniform(30, 90))
            next_break = n_req + random.randint(25, 35)
        else:
            time.sleep(random.uniform(4, 9))
    n_req += 1
    req = urllib.request.Request(API + path, headers={"Authorization": token, "User-Agent": USER_AGENT})
    while True:
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                wait = float(json.load(exc).get("retry_after", 10)) + 30
                print(f"rate limited, waiting {wait:.0f}s", flush=True)
                time.sleep(wait)
                continue
            if exc.code in (403, 404) and "/threads" in path:
                print("no access:", path, flush=True)
                return None
            if exc.code in (401, 403):
                raise SystemExit(f"stopped: Discord returned {exc.code} for {path}")
            raise


def write(msgs, name, thread=None):
    n = 0
    with open(OUT, "a") as out:
        for m in msgs:
            if sf_ms(m["id"]) < CUTOFF_MS:
                continue
            a = m["author"]
            rec = {"channel": name, "id": m["id"], "ts": m["timestamp"], "author_id": a["id"],
                   "author": a.get("global_name") or a["username"], "content": m.get("content") or ""}
            if thread:
                rec["thread"] = thread
            if m.get("attachments"):
                rec["attachments"] = [{"url": x.get("url"), "name": x.get("filename")} for x in m["attachments"]]
            if m.get("message_reference"):
                rec["reply_to"] = m["message_reference"].get("message_id")
            out.write(json.dumps(rec) + "\n")
            n += 1
    return n


def walk(cid, name, before, token, thread=None):
    """Page backwards from `before` until the cutoff; returns messages written."""
    total = 0
    while True:
        q = f"/channels/{cid}/messages?limit=100" + (f"&before={before}" if before else "")
        msgs = get(q, token) or []
        total += write(msgs, name, thread)
        if not msgs or len(msgs) < 100 or sf_ms(msgs[-1]["id"]) < CUTOFF_MS:
            return total, None
        before = msgs[-1]["id"]
        yield_state = before
        if thread is None:
            return total, yield_state  # parent channels checkpoint page by page


def run():
    with open(f"{BASE}/token") as f:
        token = f.read().strip()
    channels = load(f"{BASE}/filters.json", {}).get("channel_ids", [])
    names = {cid: v["name"] for cid, v in load(f"{BASE}/backfill_state.json", {}).items()}
    state = load(STATE, {"parents": {}, "threads_listed": {}, "threads_done": []})

    # oldest saved id per parent channel, so the year continues where 8 weeks ended
    oldest = {}
    for line in open(OUT):
        r = json.loads(line)
        if "thread" not in r and (r["channel"] not in oldest or int(r["id"]) < int(oldest[r["channel"]])):
            oldest[r["channel"]] = r["id"]

    for cid in channels:
        name = names.get(cid, cid)
        ps = state["parents"].setdefault(cid, {"before": oldest.get(name), "done": False, "count": 0})
        while not ps["done"]:
            n, nxt = walk(cid, name, ps["before"], token)
            ps["count"] += n
            ps["before"], ps["done"] = nxt, nxt is None
            save(state)
            print(f"{name} +{ps['count']} older msgs, req {n_req}", flush=True)

    if "--no-threads" in sys.argv:
        print("backfill2 done (channels only, threads skipped)", flush=True)
        return

    guild = None
    for cid in channels:
        name = names.get(cid, cid)
        if cid in state["threads_listed"]:
            continue
        threads, before = [], None
        while True:
            q = f"/channels/{cid}/threads/archived/public?limit=100" + (f"&before={before}" if before else "")
            page = get(q, token)
            if not page:
                break
            for t in page.get("threads", []):
                ts = t.get("thread_metadata", {}).get("archive_timestamp")
                if ts and datetime.fromisoformat(ts) >= CUTOFF:
                    threads.append({"id": t["id"], "name": t.get("name", "")})
            if not page.get("has_more") or not page.get("threads"):
                break
            before = page["threads"][-1]["thread_metadata"]["archive_timestamp"]
            if datetime.fromisoformat(before) < CUTOFF:
                break
        if guild is None:
            guild = (get(f"/channels/{cid}", token) or {}).get("guild_id")
        state["threads_listed"][cid] = threads
        save(state)
        print(f"{name}: {len(threads)} archived threads in range", flush=True)

    if guild:
        active = get(f"/guilds/{guild}/threads/active", token) or {}
        for t in active.get("threads", []):
            if t.get("parent_id") in state["threads_listed"]:
                lst = state["threads_listed"][t["parent_id"]]
                if all(x["id"] != t["id"] for x in lst):
                    lst.append({"id": t["id"], "name": t.get("name", "")})
        save(state)

    done = set(state["threads_done"])
    count = 0
    for cid, threads in state["threads_listed"].items():
        name = names.get(cid, cid)
        for t in threads:
            if t["id"] in done:
                continue
            if count >= MAX_THREADS:
                print("thread cap reached", flush=True)
                break
            n, _ = walk(t["id"], name, None, token, thread=t["name"][:80])
            state["threads_done"].append(t["id"])
            count += 1
            save(state)
            print(f"thread {name}/{t['name'][:40]!r}: {n} msgs, req {n_req}", flush=True)
    print("backfill2 done", flush=True)


if __name__ == "__main__":
    run()
