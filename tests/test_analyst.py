import json
import tempfile
import unittest

from framework.agents import analyst
from framework.llm import LLM, SchemaError
from framework.llm.bedrock import BedrockBackend
from tests.test_llm import FakeClient


def tool_use(*uses, text=""):
    content = ([{"text": text}] if text else []) + [
        {"toolUse": {"toolUseId": f"t{i}", "name": n, "input": inp}} for i, (n, inp) in enumerate(uses)]
    return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": "tool_use",
            "usage": {"inputTokens": 1000, "outputTokens": 50}, "metrics": {"latencyMs": 10}}


def final(text):
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn",
            "usage": {"inputTokens": 1500, "outputTokens": 100}, "metrics": {"latencyMs": 10}}


class FakeBroker:
    def __init__(self):
        self.calls = []

    def get(self, endpoint, params):
        self.calls.append((endpoint, params))
        return False, json.dumps({"endpoint": endpoint, "params": params})


def make(replies, mode="replay", tmp=None):
    client = FakeClient(replies)
    llm = LLM(cache_root=tmp or tempfile.mkdtemp(), mode=mode,
              backends={"bedrock": BedrockBackend(client=client, sleep=lambda s: None)})
    return llm, client


class TestAnalyst(unittest.TestCase):
    def test_tool_loop(self):
        llm, client = make([tool_use(("ibkr_status", {})),
                            tool_use(("ibkr_conid", {"symbol": "AAPL", "extra": 1})),
                            final("AAPL is 265598.")])
        broker = FakeBroker()
        res = analyst.run("Find AAPL", llm=llm, broker=broker)
        self.assertEqual(res.text, "AAPL is 265598.")
        self.assertEqual(res.turns, 3)
        self.assertEqual(broker.calls, [("status", {}), ("conid", {"symbol": "AAPL"})])  # unknown arg dropped
        third = client.requests[2]["messages"]
        self.assertEqual([m["role"] for m in third], ["user", "assistant", "user", "assistant", "user"])
        tr = third[-1]["content"][0]["toolResult"]
        self.assertEqual((tr["toolUseId"], tr["status"]), ("t0", "success"))
        self.assertIn("ibkr_history", [t["toolSpec"]["name"] for t in client.requests[0]["toolConfig"]["tools"]])
        self.assertGreater(res.cost_usd, 0)

    def test_unknown_tool_is_refused_without_side_effects(self):
        llm, client = make([tool_use(("place_order", {"symbol": "AAPL"})), final("cannot")])
        broker = FakeBroker()
        res = analyst.run("Buy AAPL", llm=llm, broker=broker)
        self.assertEqual(broker.calls, [])
        self.assertTrue(res.tool_calls[0]["error"])
        tr = client.requests[1]["messages"][-1]["content"][0]["toolResult"]
        self.assertEqual(tr["status"], "error")

    def test_structured_answer(self):
        schema = {"type": "object", "required": ["last"], "properties": {"last": {"type": "number"}}}
        llm, client = make([tool_use(("ibkr_snapshot", {"conids": "265598"})),
                            tool_use(("submit_answer", {"last": 358.43}))])
        res = analyst.run("AAPL last?", llm=llm, broker=FakeBroker(), output_schema=schema)
        self.assertEqual(res.data, {"last": 358.43})
        self.assertIn("submit_answer", [t["toolSpec"]["name"] for t in client.requests[0]["toolConfig"]["tools"]])

    def test_structured_answer_nudge_then_fail(self):
        schema = {"type": "object", "properties": {}}
        llm, client = make([final("done"), final("still done")])
        with self.assertRaises(SchemaError):
            analyst.run("x", llm=llm, broker=FakeBroker(), output_schema=schema)
        self.assertEqual(len(client.requests), 2)

    def test_max_turns(self):
        llm, _ = make([tool_use(("ibkr_status", {}))] * 3)
        with self.assertRaises(RuntimeError):
            analyst.run("loop", llm=llm, broker=FakeBroker(), max_turns=3)

    def test_replay_uses_cache_when_tools_return_the_same(self):
        tmp = tempfile.mkdtemp()
        llm, _ = make([tool_use(("ibkr_status", {})), final("ok")], tmp=tmp)
        analyst.run("status?", llm=llm, broker=FakeBroker())
        strict, client = make([], mode="strict", tmp=tmp)
        res = analyst.run("status?", llm=strict, broker=FakeBroker())
        self.assertEqual(res.text, "ok")
        self.assertEqual(client.requests, [])
        self.assertEqual(strict.stats.hits, 2)


if __name__ == "__main__":
    unittest.main()
