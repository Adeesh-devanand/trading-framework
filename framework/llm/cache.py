"""On-disk cache of model calls: one SQLite file per backend and model.

Layout: <root>/<backend>/<model>/cache.sqlite (root is data/llm-cache by default).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    key TEXT PRIMARY KEY,
    created_ts REAL NOT NULL,
    prompt_id TEXT NOT NULL,
    prompt_version INTEGER NOT NULL,
    request TEXT NOT NULL,
    response TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cache_read_tokens INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    latency_ms INTEGER NOT NULL
)
"""


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


class CallCache:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._conns: dict[tuple[str, str], sqlite3.Connection] = {}

    def _conn(self, backend: str, model: str) -> sqlite3.Connection:
        k = (backend, model)
        if k not in self._conns:
            d = self.root / _safe(backend) / _safe(model)
            d.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(d / "cache.sqlite")
            c.execute(_SCHEMA)
            self._conns[k] = c
        return self._conns[k]

    def get(self, backend: str, model: str, key: str) -> dict | None:
        row = self._conn(backend, model).execute(
            "SELECT response, cost_usd, latency_ms FROM calls WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        resp = json.loads(row[0])
        resp["cost_usd"], resp["latency_ms"] = row[1], row[2]
        return resp

    def put(self, backend: str, model: str, key: str, prompt_id: str, prompt_version: int,
            request: dict, response: dict, cost: float) -> None:
        u = response["usage"]
        c = self._conn(backend, model)
        c.execute(
            "INSERT OR REPLACE INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, time.time(), prompt_id, prompt_version,
             json.dumps(request, sort_keys=True), json.dumps(response, sort_keys=True),
             u["input_tokens"], u["output_tokens"], u["cache_read_tokens"], u["cache_write_tokens"],
             cost, response["latency_ms"]),
        )
        c.commit()

    def close(self) -> None:
        for c in self._conns.values():
            c.close()
        self._conns.clear()
