#!/usr/bin/env python3
"""Read-only Discord poller for the alt account.

Polls GET /channels/{id}/messages for each channel in filters.json, sends an
honest User-Agent, and forwards new messages that pass the filter to the
discord-watch:alt hook. Stops on 401/403 instead of retrying. Never posts to
Discord. The Discord token and webhook token are read from chmod-600 files and
never printed.
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

BASE = os.path.expanduser("~/.discord-watch")
API = "https://discord.com/api/v9"
HOOK_URL = "http://127.0.0.1:5476/api/hooks/agent"
SESSION = "hook:discord-watch:alt"
NAME = "discord-watch:alt"
USER_AGENT = "discord-watch/0.1 (personal read-only poller)"
POLL_SECS = 45
GAP_SECS = 3
STATE = f"{BASE}/state.json"
HISTORY = f"{BASE}/history.jsonl"
STOPPED = f"{BASE}/STOPPED"
# Messages now reach the Discord Desk chat through the feeder cron
# (~/.kiro/crew/crons/discord_desk.py), which reads messages.log. The hook is
# kept only for the "poller stopped" alert.
FORWARD_TO_HOOK = False


def read_secret(path):
    with open(path) as f:
        return f.read().strip()


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


class Stop(Exception):
    pass


def discord_get(path, token):
    req = urllib.request.Request(
        API + path,
        headers={"Authorization": token, "User-Agent": USER_AGENT},
    )
    while True:
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry = json.load(exc).get("retry_after", 5)
                time.sleep(float(retry) + 1)
                continue
            if exc.code in (401, 403):
                raise Stop(f"Discord returned {exc.code} for {path}")
            raise


def post_hook(text, hook, key_suffix=None):
    suffix = key_suffix or str(int(time.time() * 1000))
    message = "Relay this Discord message verbatim in your reply, no commentary:\n" + text
    body = json.dumps(
        {"message": message, "sessionKey": f"{SESSION}:{suffix}", "name": NAME}
    ).encode()
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {hook['token']}",
    }
    signing = hook.get("signing_secret")
    if signing:
        ts = str(int(time.time()))
        sig = hmac.new(signing.encode(), ts.encode() + b"." + body, hashlib.sha256)
        headers["X-KiroCrew-Timestamp"] = ts
        headers["X-KiroCrew-Signature"] = "sha256=" + sig.hexdigest()
    req = urllib.request.Request(HOOK_URL, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def matches(msg, filters):
    authors = set(filters.get("author_ids", []))
    keywords = [k.lower() for k in filters.get("keywords", [])]
    if authors and msg["author"]["id"] in authors:
        return True
    if not keywords:
        return not authors
    text = (msg.get("content") or "").lower()
    return any(k in text for k in keywords)


def append_history(msg, name):
    """Append the message to history.jsonl in the backfill record format (the backtest's raw stream)."""
    a = msg["author"]
    rec = {"channel": name, "id": msg["id"], "ts": msg["timestamp"], "author_id": a["id"],
           "author": a.get("global_name") or a["username"], "content": msg.get("content") or ""}
    if msg.get("attachments"):
        rec["attachments"] = [{"url": x.get("url"), "name": x.get("filename")} for x in msg["attachments"]]
    if msg.get("message_reference"):
        rec["reply_to"] = msg["message_reference"].get("message_id")
    with open(HISTORY, "a") as f:
        f.write(json.dumps(rec) + "\n")


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def run():
    token = read_secret(f"{BASE}/token")
    hook = load_json(f"{BASE}/webhook.json", None)
    filters = load_json(f"{BASE}/filters.json", {})
    channels = filters.get("channel_ids", [])
    if not channels:
        raise SystemExit("filters.json has no channel_ids")
    state = load_json(STATE, {})
    names = {}
    for cid in channels:
        info = discord_get(f"/channels/{cid}", token)
        names[cid] = "#" + info.get("name", cid)
        if cid not in state:
            latest = discord_get(f"/channels/{cid}/messages?limit=1", token)
            state[cid] = latest[0]["id"] if latest else "0"
        time.sleep(GAP_SECS)
    save_state(state)
    print(f"watching {len(channels)} channel(s)", flush=True)

    while True:
        for cid in channels:
            msgs = discord_get(f"/channels/{cid}/messages?after={state[cid]}&limit=50", token)
            for msg in sorted(msgs, key=lambda m: int(m["id"])):
                state[cid] = msg["id"]
                append_history(msg, names[cid])
                if matches(msg, filters):
                    author = msg["author"].get("global_name") or msg["author"]["username"]
                    text = f"[{names[cid]}] {author}: {msg.get('content') or '(no text)'}"
                    with open(f"{BASE}/messages.log", "a") as lf:
                        lf.write(f"{msg['timestamp']} {text}\n")
                    hook = load_json(f"{BASE}/webhook.json", None) if FORWARD_TO_HOOK else None
                    if hook:
                        try:
                            status = post_hook(text, hook, msg["id"])
                            print("hook status", status, msg["id"], flush=True)
                        except Exception as exc:
                            print("hook error", msg["id"], exc, flush=True)
                    print("forwarded", names[cid], msg["id"], flush=True)
            save_state(state)
            time.sleep(GAP_SECS)
        time.sleep(POLL_SECS)


if __name__ == "__main__":
    # A 401/403 means the token is refused: record it, alert if a hook is reachable, and exit 0 so
    # systemd (Restart=on-failure) does not keep retrying a refused token. Remove STOPPED to restart.
    if os.path.exists(STOPPED):
        raise SystemExit(f"not starting: {STOPPED} exists")
    try:
        run()
    except Stop as exc:
        note = f"discord-watch stopped: {exc}. The alt's token may be invalid or banned."
        print(note, flush=True)
        with open(STOPPED, "w") as f:
            f.write(note + "\n")
        hook = load_json(f"{BASE}/webhook.json", None)
        if hook:
            try:
                post_hook(note, hook)
            except Exception as err:
                print("alert hook unreachable:", err, flush=True)
