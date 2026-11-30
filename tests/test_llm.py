import copy
import tempfile
import unittest

from framework.llm import LLM, BudgetExceeded, CacheMiss, SchemaError, cache_key, cost_usd, resolve
from framework.llm.bedrock import BedrockBackend, BedrockError

SCHEMA = {
    "type": "object",
    "required": ["verdict", "confidence"],
    "properties": {
        "verdict": {"type": "string", "enum": ["noise", "keep"]},
        "confidence": {"type": "number"},
    },
}


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": code}}


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def converse(self, **req):
        self.requests.append(copy.deepcopy(req))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def text_reply(text, inp=100, out=10):
    return {"output": {"message": {"content": [{"text": text}]}}, "stopReason": "end_turn",
            "usage": {"inputTokens": inp, "outputTokens": out}, "metrics": {"latencyMs": 50}}


def tool_reply(data, inp=200, out=20, cache_read=0):
    return {"output": {"message": {"content": [{"toolUse": {"toolUseId": "t1", "name": "respond", "input": data}}]}},
            "stopReason": "tool_use",
            "usage": {"inputTokens": inp, "outputTokens": out, "cacheReadInputTokens": cache_read},
            "metrics": {"latencyMs": 80}}


def make(replies, **kw):
    client = FakeClient(replies)
    backend = BedrockBackend(client=client, sleep=lambda s: None)
    tmp = tempfile.mkdtemp()
    return LLM(cache_root=tmp, backends={"bedrock": backend}, **kw), client, tmp


CALL = dict(backend="bedrock", model="haiku-4.5", prompt_id="news-screen", prompt_version=1,
            system="You screen news.", user="Headline: X")


class TestLLM(unittest.TestCase):
    def test_replay_caches_second_call(self):
        llm, client, _ = make([text_reply("OK")])
        a = llm.call(**CALL)
        b = llm.call(**CALL)
        self.assertFalse(a.cached)
        self.assertTrue(b.cached)
        self.assertEqual(b.text, "OK")
        self.assertEqual(len(client.requests), 1)
        self.assertEqual((llm.stats.hits, llm.stats.misses), (1, 1))
        self.assertAlmostEqual(b.cost_usd, a.cost_usd)

    def test_cache_survives_new_instance(self):
        llm, _, tmp = make([text_reply("OK")])
        llm.call(**CALL)
        llm2 = LLM(cache_root=tmp, mode="strict", backends={"bedrock": None})
        self.assertTrue(llm2.call(**CALL).cached)

    def test_strict_miss_raises(self):
        llm, client, _ = make([], mode="strict")
        with self.assertRaises(CacheMiss):
            llm.call(**CALL)
        self.assertEqual(client.requests, [])

    def test_live_always_calls(self):
        llm, client, _ = make([text_reply("A"), text_reply("B")], mode="live")
        llm.call(**CALL)
        self.assertEqual(llm.call(**CALL).text, "B")
        self.assertEqual(len(client.requests), 2)

    def test_prompt_version_changes_key(self):
        k1 = cache_key("bedrock", "m", "p", 1, "s", "u", {}, None)
        k2 = cache_key("bedrock", "m", "p", 2, "s", "u", {}, None)
        self.assertNotEqual(k1, k2)

    def test_key_ignores_dict_order(self):
        a = cache_key("bedrock", "m", "p", 1, "s", "u", {"a": 1, "b": 2}, {"x": 1, "y": 2})
        b = cache_key("bedrock", "m", "p", 1, "s", "u", {"b": 2, "a": 1}, {"y": 2, "x": 1})
        self.assertEqual(a, b)

    def test_alias_and_id_share_cache(self):
        llm, client, _ = make([text_reply("OK")])
        llm.call(**CALL)
        r = llm.call(**{**CALL, "model": resolve("haiku-4.5").model_id})
        self.assertTrue(r.cached)
        self.assertEqual(len(client.requests), 1)

    def test_budget(self):
        llm, _, _ = make([text_reply("A", 600, 50), text_reply("B")], token_budget=500)
        llm.call(**CALL)
        with self.assertRaises(BudgetExceeded):
            llm.call(**{**CALL, "user": "other"})

    def test_structured_output(self):
        llm, client, _ = make([tool_reply({"verdict": "keep", "confidence": 0.8})])
        r = llm.call(**CALL, output_schema=SCHEMA, cache_system=True)
        self.assertEqual(r.data, {"verdict": "keep", "confidence": 0.8})
        req = client.requests[0]
        self.assertEqual(req["toolConfig"]["toolChoice"], {"tool": {"name": "respond"}})
        self.assertEqual(req["system"][-1], {"cachePoint": {"type": "default"}})
        self.assertEqual(req["inferenceConfig"]["temperature"], 0.0)

    def test_bad_structured_output_not_cached(self):
        llm, client, tmp = make([tool_reply({"verdict": "maybe", "confidence": 1})])
        with self.assertRaises(SchemaError):
            llm.call(**CALL, output_schema=SCHEMA)
        strict = LLM(cache_root=tmp, mode="strict", backends={"bedrock": None})
        with self.assertRaises(CacheMiss):
            strict.call(**CALL, output_schema=SCHEMA)

    def test_bool_is_not_a_number(self):
        llm, _, _ = make([tool_reply({"verdict": "keep", "confidence": True})])
        with self.assertRaises(SchemaError):
            llm.call(**CALL, output_schema=SCHEMA)

    def test_retry_on_throttle_then_success(self):
        llm, client, _ = make([FakeError("ThrottlingException"), text_reply("OK")])
        self.assertEqual(llm.call(**CALL).text, "OK")
        self.assertEqual(len(client.requests), 2)

    def test_access_denied_not_retried(self):
        llm, client, _ = make([FakeError("AccessDeniedException")])
        with self.assertRaises(BedrockError) as ctx:
            llm.call(**CALL)
        self.assertEqual(ctx.exception.code, "AccessDeniedException")
        self.assertEqual(len(client.requests), 1)

    def test_cost(self):
        m = resolve("sonnet-4.6")
        c = cost_usd(m, {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_tokens": 1_000_000})
        self.assertAlmostEqual(c, 3.00 + 1.50 + 0.30)

    def test_unknown_model(self):
        with self.assertRaises(KeyError):
            resolve("gpt-9")


if __name__ == "__main__":
    unittest.main()
