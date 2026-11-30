"""The LLM layer: one call() for every bot and preprocessor, cached by everything that shapes the answer.

Modes (ARCHITECTURE.md 3.7):
- live:   always call the model and store the answer.
- replay: answer from the cache; call the model only on a miss, within the token budget.
- strict: answer from the cache; a miss is an error.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .cache import CallCache
from .models import cost_usd, resolve

MODES = ("live", "replay", "strict")


class CacheMiss(LookupError):
    pass


class BudgetExceeded(RuntimeError):
    pass


class SchemaError(ValueError):
    pass


@dataclass
class LLMResult:
    text: str
    data: dict | None
    usage: dict
    cost_usd: float
    latency_ms: int
    cached: bool
    key: str
    model: str
    stop_reason: str | None


@dataclass
class Stats:
    hits: int = 0
    misses: int = 0
    tokens: int = 0  # tokens spent on real model calls in this process
    cost_usd: float = 0.0
    by_prompt: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"hits": self.hits, "misses": self.misses, "tokens": self.tokens,
                "cost_usd": round(self.cost_usd, 6), "by_prompt": self.by_prompt}


def cache_key(backend: str, model_id: str, prompt_id: str, prompt_version: int, system: str,
              user: str, params: dict, output_schema: dict | None) -> str:
    blob = json.dumps(
        {"backend": backend, "model": model_id, "prompt_id": prompt_id,
         "prompt_version": prompt_version, "system": system, "user": user,
         "params": params, "output_schema": output_schema},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def validate(value, schema: dict, path: str = "$") -> None:
    """Small JSON-schema subset: type, properties, required, items, enum."""
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool,
             "integer": int, "number": (int, float), "null": type(None)}
    if t:
        allowed = t if isinstance(t, list) else [t]
        ok = any(isinstance(value, types[a]) and not (a in ("integer", "number") and isinstance(value, bool))
                 for a in allowed)
        if not ok:
            raise SchemaError(f"{path}: expected {t}, got {type(value).__name__}")
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaError(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                raise SchemaError(f"{path}: missing required field {name!r}")
        for name, sub in schema.get("properties", {}).items():
            if name in value:
                validate(value[name], sub, f"{path}.{name}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{i}]")


class LLM:
    def __init__(self, cache_root: str | Path = "data/llm-cache", mode: str = "replay",
                 token_budget: int | None = None, backends: dict | None = None):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.mode = mode
        self.token_budget = token_budget
        self.cache = CallCache(cache_root)
        self.backends = backends or {}
        self.stats = Stats()

    def _backend(self, name: str):
        if name not in self.backends:
            if name != "bedrock":
                raise KeyError(f"backend {name!r} not configured")
            from .bedrock import BedrockBackend

            self.backends[name] = BedrockBackend()
        return self.backends[name]

    def call(self, *, backend: str, model: str, prompt_id: str, prompt_version: int,
             user: str, system: str = "", output_schema: dict | None = None,
             params: dict | None = None, cache_system: bool = False) -> LLMResult:
        m = resolve(model)
        params = dict(params or {})
        key = cache_key(backend, m.model_id, prompt_id, prompt_version, system, user, params, output_schema)
        per = self.stats.by_prompt.setdefault(f"{prompt_id}@v{prompt_version}", {"hits": 0, "misses": 0})

        if self.mode != "live":
            hit = self.cache.get(backend, m.alias, key)
            if hit is not None:
                self.stats.hits += 1
                per["hits"] += 1
                return self._result(hit, m.alias, key, cached=True)
            if self.mode == "strict":
                raise CacheMiss(f"{prompt_id}@v{prompt_version} on {m.alias}: no cached answer ({key[:12]})")

        if self.token_budget is not None and self.stats.tokens >= self.token_budget:
            raise BudgetExceeded(f"token budget {self.token_budget} spent ({self.stats.tokens})")

        be = self._backend(backend)
        request = be.build_request(m.model_id, system, user, params, output_schema, cache_system)
        resp = be.converse(request)
        if output_schema is not None:
            if resp["data"] is None:
                raise SchemaError(f"{prompt_id}: model returned no structured output")
            validate(resp["data"], output_schema)

        cost = cost_usd(m, resp["usage"])
        self.cache.put(backend, m.alias, key, prompt_id, prompt_version, request, resp, cost)
        self.stats.misses += 1
        per["misses"] += 1
        self.stats.tokens += resp["usage"]["input_tokens"] + resp["usage"]["output_tokens"]
        self.stats.cost_usd += cost
        resp["cost_usd"] = cost
        return self._result(resp, m.alias, key, cached=False)

    @staticmethod
    def _result(r: dict, alias: str, key: str, cached: bool) -> LLMResult:
        return LLMResult(text=r["text"], data=r["data"], usage=r["usage"], cost_usd=r["cost_usd"],
                         latency_ms=r["latency_ms"], cached=cached, key=key, model=alias,
                         stop_reason=r.get("stop_reason"))
