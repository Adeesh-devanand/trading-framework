#!/usr/bin/env python3
"""One-off, read-only history backfill for the alt account.

Walks GET /channels/{id}/messages?before=<oldest>&limit=100 backwards until
messages are older than CUTOFF_DAYS. Requests are slow and unevenly spaced
(8-20 s apart, with a 1-3 min break every ~20 requests), and the honest
User-Agent from poller.py is kept. Writes history.jsonl (chmod 600) and
resumes from backfill_state.json if restarted. Stops on 401/403.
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
CUTOFF_DAYS = 56
OUT = f"{BASE}/history.jsonl"
STATE = f"{BASE}/backfill_state.json"
DISCORD_EPOCH_MS = 1420070400000


def snowflake_ms(sid):
    return (int(sid) >> 22) + DISCORD_EPOCH_MS


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def get(path, token):
    req = urllib.request.Request(API + path, headers={"Authorization": token, "User-Agent": USER_AGENT})
    while True:
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry = float(json.load(exc).get("retry_after", 10))
                print(f"rate limited, waiting {retry + 30:.0f}s", flush=True)
                time.sleep(retry + 30)
                continue
            if exc.code in (401, 403):
                raise SystemExit(f"stopped: Discord returned {exc.code} for {path}")
            raise


def pause(count):
    if count and count % random.randint(18, 24) == 0:
        time.sleep(random.uniform(60, 180))
    else:
        time.sleep(random.uniform(8, 20))


def run():
    with open(f"{BASE}/token") as f:
        token = f.read().strip()
    channels = load_json(f"{BASE}/filters.json", {}).get("channel_ids", [])
    cutoff_ms = int(time.time() * 1000) - CUTOFF_DAYS * 86400 * 1000
    state = load_json(STATE, {})
    requests = 0
    if not os.path.exists(OUT):
        open(OUT, "w").close()
        os.chmod(OUT, 0o600)
    for cid in channels:
        cs = state.setdefault(cid, {"before": None, "done": False, "count": 0})
        if cs["done"]:
            continue
        if "name" not in cs:
            cs["name"] = "#" + get(f"/channels/{cid}", token).get("name", cid)
            requests += 1
            pause(requests)
        while not cs["done"]:
            q = f"/channels/{cid}/messages?limit=100" + (f"&before={cs['before']}" if cs["before"] else "")
            msgs = get(q, token)
            requests += 1
            with open(OUT, "a") as out:
                for m in msgs:
                    if snowflake_ms(m["id"]) < cutoff_ms:
                        continue
                    a = m["author"]
                    out.write(json.dumps({
                        "channel": cs["name"], "id": m["id"], "ts": m["timestamp"],
                        "author_id": a["id"], "author": a.get("global_name") or a["username"],
                        "content": m.get("content") or "",
                    }) + "\n")
                    cs["count"] += 1
            if not msgs or snowflake_ms(msgs[-1]["id"]) < cutoff_ms or len(msgs) < 100:
                cs["done"] = True
            else:
                cs["before"] = msgs[-1]["id"]
            save_state(state)
            print(f"{cs['name']} {cs['count']} msgs, req {requests}", flush=True)
            pause(requests)
    print("backfill done", flush=True)


if __name__ == "__main__":
    run()
