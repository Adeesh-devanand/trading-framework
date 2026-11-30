"""Smoke test of the LLM layer against real Bedrock. Run on the trading host (instance role).

    python3 experiments/smoke_bedrock.py [model-alias]

Makes two real calls (a plain one and a structured one, about 300 tokens in total, well under $0.01),
then repeats both to show they come from the cache.
"""
import sys
import tempfile

sys.path.insert(0, ".")
from framework.llm import LLM  # noqa: E402

model = sys.argv[1] if len(sys.argv) > 1 else "haiku-4.5"
llm = LLM(cache_root=tempfile.mkdtemp(prefix="llm-smoke-"), mode="replay", token_budget=5_000)
schema = {"type": "object", "required": ["verdict", "reason"],
          "properties": {"verdict": {"type": "string", "enum": ["noise", "keep"]},
                         "reason": {"type": "string"}}}

for _ in range(2):
    a = llm.call(backend="bedrock", model=model, prompt_id="smoke-plain", prompt_version=1,
                 user="Reply with OK and nothing else.", params={"max_tokens": 5})
    b = llm.call(backend="bedrock", model=model, prompt_id="smoke-structured", prompt_version=1,
                 system="You screen headlines for a stock trader.",
                 user="Headline: 'Apple to report quarterly results on Thursday.' Is it noise or worth keeping?",
                 output_schema=schema, params={"max_tokens": 200})
    print(f"plain: {a.text!r} cached={a.cached} tokens={a.usage} ${a.cost_usd:.6f} {a.latency_ms}ms")
    print(f"structured: {b.data} cached={b.cached} ${b.cost_usd:.6f} {b.latency_ms}ms")
print("stats:", llm.stats.as_dict())
