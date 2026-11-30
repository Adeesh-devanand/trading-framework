"""Shared helpers: paths, config, cached HTTP JSON, US/Eastern dates."""

import hashlib
import json
import os
import time
import urllib.request
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
ROOT = os.environ.get("NEWS_DATA_DIR", os.path.expanduser("~/.local/share/trading-framework/news"))
CACHE = os.path.join(ROOT, "cache")
STATE = os.path.join(ROOT, "state")
ET = ZoneInfo("America/New_York")


def load_config():
    with open(CONFIG) as f:
        cfg = json.load(f)
    if cfg.get("finnhub_key_file"):
        cfg["finnhub_key_file"] = os.path.expanduser(cfg["finnhub_key_file"])
    return cfg


def get_json(url, headers=None, timeout=30, ttl=0):
    """GET a URL and parse JSON. With ttl > 0, reuse a cached copy younger than ttl seconds.

    The cache file name is a hash of the URL, so a key in the query string never
    appears on disk; only the response body is stored.
    """
    path = None
    if ttl:
        os.makedirs(CACHE, exist_ok=True)
        path = os.path.join(CACHE, hashlib.sha1(url.encode()).hexdigest() + ".json")
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl:
            with open(path) as f:
                return json.load(f)
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "trading-desk/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    if path:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    return data


def et_today():
    return datetime.now(ET).date()


def et_date_from_ms(ms):
    return datetime.fromtimestamp(ms / 1000, tz=ET).date()


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(s):
    return date.fromisoformat(str(s)[:10])
