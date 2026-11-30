"""LLM layer. Usage:

    from framework.llm import LLM
    llm = LLM(mode="replay", token_budget=2_000_000)
    r = llm.call(backend="bedrock", model="haiku-4.5", prompt_id="news-screen", prompt_version=1,
                 system="...", user="...", output_schema={...})
    r.data, r.cost_usd, r.cached
"""
from .core import LLM, BudgetExceeded, CacheMiss, LLMResult, SchemaError, cache_key, validate
from .models import MODELS, cost_usd, resolve

__all__ = ["LLM", "LLMResult", "CacheMiss", "BudgetExceeded", "SchemaError", "cache_key",
           "validate", "MODELS", "resolve", "cost_usd"]
