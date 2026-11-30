#!/usr/bin/env python3
"""Read-only forward gap fill: for each channel in filters.json, page forward from the newest
message saved in history.jsonl up to now, and append the missing messages in the same record
format. Same honest User-Agent and pacing as backfill2.py (4-9 s between requests). Stops on
401/403. At the end it moves the poller's state.json to the newest id per channel, so the poller
resumes after the gap instead of re-reading it.
"""
import json
import os
import random
import time
import urllib.error
import urllib.request

BASE = os.path.expanduser("~/.discord-watch")
API = "https://discord.com/api/v9"
USER_AGENT = "discord-watch/0.1 (personal read-only poller)"
OUT = f"{BASE}/history.jsonl"
STATE = f"{BASE}/state.json"
n_req = 0


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def get(path, token):
    global n_req
    if n_req:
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
            if exc.code in (401, 403):
                raise SystemExit(f"stopped: Discord returned {exc.code} for {path}")
            raise


def record(m, name):
    a = m["author"]
    rec = {"channel": name, "id": m["id"], "ts": m["timestamp"], "author_id": a["id"],
           "author": a.get("global_name") or a["username"], "content": m.get("content") or ""}
    if m.get("attachments"):
        rec["attachments"] = [{"url": x.get("url"), "name": x.get("filename")} for x in m["attachments"]]
    if m.get("message_reference"):
        rec["reply_to"] = m["message_reference"].get("message_id")
    return rec


def run():
    with open(f"{BASE}/token") as f:
        token = f.read().strip()
    channels = load(f"{BASE}/filters.json", {}).get("channel_ids", [])
    newest, seen = {}, set()
    for line in open(OUT):
        r = json.loads(line)
        seen.add(r["id"])
        if "thread" not in r and (r["channel"] not in newest or int(r["id"]) > int(newest[r["channel"]])):
            newest[r["channel"]] = r["id"]
    state = load(STATE, {})
    total = 0
    for cid in channels:
        name = "#" + get(f"/channels/{cid}", token).get("name", cid)
        after = newest.get(name) or state.get(cid)
        if not after:
            print(f"{name}: no starting point, skipped", flush=True)
            continue
        n = 0
        while True:
            msgs = get(f"/channels/{cid}/messages?after={after}&limit=100", token) or []
            msgs = sorted(msgs, key=lambda m: int(m["id"]))
            with open(OUT, "a") as out:
                for m in msgs:
                    if m["id"] not in seen:
                        out.write(json.dumps(record(m, name)) + "\n")
                        seen.add(m["id"])
                        n += 1
            if msgs:
                after = msgs[-1]["id"]
            if len(msgs) < 100:
                break
        if int(after) > int(state.get(cid, "0")):
            state[cid] = after
        total += n
        print(f"{name}: +{n} messages after the gap, req {n_req}", flush=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)
    print(f"gapfill done: {total} messages", flush=True)


if __name__ == "__main__":
    run()
