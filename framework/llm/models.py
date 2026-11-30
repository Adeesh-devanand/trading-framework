"""Model aliases and prices for the LLM layer.

Prices are USD per million tokens for us-east-2, global cross-region profile, standard tier,
from the AWS Price List API (service code AmazonBedrockFoundationModels), read 2026-11-30.
The `us.` regional profiles cost about 10% more; we always call the `global.` profiles.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_write: float  # 5-minute cache write
    cache_read: float


@dataclass(frozen=True)
class Model:
    alias: str
    model_id: str  # Bedrock inference profile id passed to Converse
    price: Price


MODELS: dict[str, Model] = {
    m.alias: m
    for m in (
        Model("haiku-4.5", "global.anthropic.claude-haiku-4-5-20251001-v1:0", Price(1.00, 5.00, 1.25, 0.10)),
        Model("sonnet-4.6", "global.anthropic.claude-sonnet-4-6", Price(3.00, 15.00, 3.75, 0.30)),
        # Not callable on this account yet (AWS hold, support case open). Haiku 5.5 has a
        # long-context tier at 5x these prices; the threshold is not in the price list.
        Model("haiku-5.5", "global.anthropic.claude-haiku-5-5", Price(0.10, 0.50, 0.125, 0.01)),
        Model("sonnet-5.5", "global.anthropic.claude-sonnet-5-5", Price(2.00, 10.00, 2.50, 0.10)),
    )
}

_BY_ID = {m.model_id: m for m in MODELS.values()}


def resolve(model: str) -> Model:
    """Accept an alias ("haiku-4.5") or a full profile id."""
    if model in MODELS:
        return MODELS[model]
    if model in _BY_ID:
        return _BY_ID[model]
    raise KeyError(f"unknown model {model!r}; known aliases: {sorted(MODELS)}")


def cost_usd(model: Model, usage: dict) -> float:
    p = model.price
    return (
        usage.get("input_tokens", 0) * p.input
        + usage.get("output_tokens", 0) * p.output
        + usage.get("cache_write_tokens", 0) * p.cache_write
        + usage.get("cache_read_tokens", 0) * p.cache_read
    ) / 1_000_000
