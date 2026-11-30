"""Append-only audit log (JSON lines) and the HALT switch.

The audit log is also the account layer's durable state: replaying it rebuilds every sub-account
(see AccountManager.restore). Records are never edited or deleted.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Iterator


def _default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, Enum):
        return o.value
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if is_dataclass(o):
        return asdict(o)
    raise TypeError(f"not serializable: {type(o).__name__}")


class AuditLog:
    def __init__(self, path: str | Path, fsync: bool = True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync = fsync
        self.seq = sum(1 for _ in self.read())

    def append(self, kind: str, ts: datetime, **data: Any) -> dict:
        self.seq += 1
        rec = {"seq": self.seq, "ts": ts, "kind": kind, **data}
        line = json.dumps(rec, default=_default, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            if self.fsync:
                os.fsync(f.fileno())
        return json.loads(line)

    def read(self) -> Iterator[dict]:
        if not self.path.exists():
            return
        with self.path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)


class HaltSwitch:
    """New orders are refused while the file exists. Cancels still go through."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def active(self) -> bool:
        return self.path.exists()

    def set(self, reason: str) -> None:
        """Raise HALT. Called when the account-wide breaker trips. Only a human removes the file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(reason + "\n", encoding="utf-8")

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
