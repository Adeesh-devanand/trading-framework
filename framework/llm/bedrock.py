"""Amazon Bedrock backend (Converse API).

Structured output uses one forced tool whose input schema is the caller's JSON schema.
Credentials come from the default chain (the trading host's instance role).
"""
from __future__ import annotations

import random
import time

RETRYABLE = {
    "ThrottlingException",
    "ServiceUnavailableException",
    "ModelNotReadyException",
    "InternalServerException",
}
_TOOL = "respond"


class BedrockError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


def _error_code(exc: Exception) -> str | None:
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        return resp.get("Error", {}).get("Code")
    return None


class BedrockBackend:
    name = "bedrock"

    def __init__(self, region: str = "us-east-2", client=None, max_retries: int = 6, sleep=time.sleep):
        if client is None:
            import boto3  # imported here so tests run without boto3

            client = boto3.client("bedrock-runtime", region_name=region)
        self.client = client
        self.max_retries = max_retries
        self.sleep = sleep

    def build_request(self, model_id: str, system: str, user: str, params: dict,
                      output_schema: dict | None, cache_system: bool) -> dict:
        sys_blocks: list[dict] = [{"text": system}] if system else []
        if cache_system and sys_blocks:
            sys_blocks.append({"cachePoint": {"type": "default"}})
        req = {
            "modelId": model_id,
            "messages": [{"role": "user", "content": [{"text": user}]}],
            "inferenceConfig": {
                "maxTokens": int(params.get("max_tokens", 2048)),
                "temperature": float(params.get("temperature", 0.0)),
            },
        }
        if sys_blocks:
            req["system"] = sys_blocks
        if output_schema is not None:
            req["toolConfig"] = {
                "tools": [{"toolSpec": {
                    "name": _TOOL,
                    "description": "Return the answer in exactly this structure.",
                    "inputSchema": {"json": output_schema},
                }}],
                "toolChoice": {"tool": {"name": _TOOL}},
            }
        return req

    def converse(self, request: dict) -> dict:
        for attempt in range(self.max_retries + 1):
            t0 = time.monotonic()
            try:
                raw = self.client.converse(**request)
            except Exception as exc:  # botocore ClientError carries .response
                code = _error_code(exc)
                if code in RETRYABLE and attempt < self.max_retries:
                    self.sleep(min(30.0, 2.0 ** attempt) + random.uniform(0, 1))
                    continue
                if code:
                    raise BedrockError(code, str(exc)) from exc
                raise
            latency_ms = int((time.monotonic() - t0) * 1000)
            return self._parse(raw, latency_ms)
        raise AssertionError("unreachable")

    @staticmethod
    def _parse(raw: dict, latency_ms: int) -> dict:
        blocks = raw.get("output", {}).get("message", {}).get("content", [])
        text = "".join(b["text"] for b in blocks if "text" in b)
        data = next((b["toolUse"]["input"] for b in blocks if "toolUse" in b), None)
        u = raw.get("usage", {})
        return {
            "text": text,
            "data": data,
            "stop_reason": raw.get("stopReason"),
            "latency_ms": int(raw.get("metrics", {}).get("latencyMs", latency_ms)),
            "usage": {
                "input_tokens": u.get("inputTokens", 0),
                "output_tokens": u.get("outputTokens", 0),
                "cache_read_tokens": u.get("cacheReadInputTokens", 0),
                "cache_write_tokens": u.get("cacheWriteInputTokens", 0),
            },
        }
