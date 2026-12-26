"""Optional cloud provider adapters (disabled by default via CloudRoutingPolicy)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.adapters.base import CapabilityReport, ProviderError
from app.adapters.openaicompatible import OpenAICompatibleAdapter

ANTHROPIC_API_VERSION = "2023-06-01"


class OpenAIAdapter(OpenAICompatibleAdapter):
    """Optional OpenAI cloud adapter. Requires explicit cloud opt-in."""

    provider_type = "openai"
    is_cloud = True
    default_health_path = "/v1/models"

    def validate_configuration(self) -> tuple[bool, list[str]]:
        ok, errors = super().validate_configuration()
        if not self.config.api_key:
            errors.append("OpenAI cloud adapter requires a credential reference")
        return (len(errors) == 0 and ok, errors)


class AnthropicAdapter(OpenAICompatibleAdapter):
    """Native Anthropic Messages API adapter (/v1/messages, x-api-key, anthropic-version).

    Translates OpenAI-compatible chat completion payloads & responses to/from Anthropic's
    native contract. Remains disabled by default via CloudRoutingPolicy (is_cloud=True).
    """

    provider_type = "anthropic"
    is_cloud = True
    default_health_path = "/v1/models"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = dict(self.config.extra_headers)
            headers["anthropic-version"] = headers.get("anthropic-version", ANTHROPIC_API_VERSION)
            headers["content-type"] = "application/json"
            if self.config.api_key:
                headers["x-api-key"] = self.config.api_key
            self._client = httpx.AsyncClient(
                base_url=self.config.base_url.rstrip("/"),
                headers=headers,
                verify=self.config.tls_verify,
                timeout=httpx.Timeout(self.config.timeout_seconds, connect=10.0),
                transport=self._transport,
            )
        return self._client

    def validate_configuration(self) -> tuple[bool, list[str]]:
        ok, errors = super().validate_configuration()
        if not self.config.api_key:
            errors.append("Anthropic cloud adapter requires a credential reference")
        return (len(errors) == 0 and ok, errors)

    def _to_anthropic_payload(self, payload: dict[str, Any], *, stream: bool) -> dict[str, Any]:
        raw_messages = payload.get("messages", [])
        system_parts: list[str] = []
        messages: list[dict[str, Any]] = []
        for msg in raw_messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role", "user"))
            content = msg.get("content", "")
            if role == "system":
                system_parts.append(str(content))
            elif role in ("user", "assistant"):
                messages.append({"role": role, "content": content})
            else:
                messages.append({"role": "user", "content": str(content)})

        body: dict[str, Any] = {
            "model": payload["model"],
            "messages": messages,
            "max_tokens": int(payload.get("max_tokens", 1024)),
            "stream": stream,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        if "temperature" in payload:
            body["temperature"] = payload["temperature"]
        if "stop" in payload and payload["stop"]:
            stops = payload["stop"] if isinstance(payload["stop"], list) else [str(payload["stop"])]
            body["stop_sequences"] = stops
        return body

    @staticmethod
    def _from_anthropic_response(data: dict[str, Any], fallback_model: str) -> dict[str, Any]:
        blocks = data.get("content", [])
        text_parts = [
            str(b.get("text", ""))
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        stop_reason = data.get("stop_reason")
        finish_reason = "length" if stop_reason == "max_tokens" else "stop"
        usage = data.get("usage", {}) if isinstance(data.get("usage"), dict) else {}
        prompt_tokens = int(usage.get("input_tokens", 0))
        completion_tokens = int(usage.get("output_tokens", 0))
        return {
            "id": str(data.get("id") or f"chatcmpl-{uuid.uuid4().hex[:12]}"),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(data.get("model") or fallback_model),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "".join(text_parts)},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }

    async def get_capabilities(self) -> CapabilityReport:
        report = await super().get_capabilities()
        report.provider_type = self.provider_type
        report.streaming = True
        report.tool_calling = True
        report.vision = True
        return report

    async def create_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        req_body = self._to_anthropic_payload(payload, stream=False)
        timeout = timeout_seconds or self.config.timeout_seconds
        try:
            resp = await asyncio.wait_for(
                self._get_client().post("/v1/messages", json=req_body, timeout=timeout),
                timeout=timeout,
            )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderError("Anthropic completion timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Anthropic network error: {exc}", error_code="network_error") from exc

        self._raise_for_status(resp)
        data = resp.json()
        if not isinstance(data, dict):
            raise ProviderError("Invalid Anthropic response format", retryable=False)
        return self._from_anthropic_response(data, str(payload.get("model", "")))

    async def stream_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[str]:
        req_body = self._to_anthropic_payload(payload, stream=True)
        timeout = timeout_seconds or self.config.timeout_seconds
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        model = str(payload.get("model", ""))
        try:
            async with self._get_client().stream(
                "POST",
                "/v1/messages",
                json=req_body,
                timeout=timeout,
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._raise_for_status(resp)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    ev_type = event.get("type")
                    if ev_type == "content_block_delta":
                        delta = event.get("delta", {})
                        if delta.get("type") == "text_delta":
                            chunk = {
                                "id": completion_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": str(delta.get("text", ""))},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                            yield f"data: {json.dumps(chunk)}"
                    elif ev_type == "message_stop":
                        final = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": model,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        }
                        yield f"data: {json.dumps(final)}"
                        yield "data: [DONE]"
                        return
        except httpx.TimeoutException as exc:
            raise ProviderError("Anthropic streaming timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Anthropic streaming error: {exc}", error_code="network_error") from exc


class GeminiAdapter(OpenAICompatibleAdapter):
    """Optional Gemini cloud adapter (OpenAI-compatible endpoint). Requires explicit cloud opt-in."""

    provider_type = "gemini"
    is_cloud = True
    default_health_path = "/v1/models"

    def validate_configuration(self) -> tuple[bool, list[str]]:
        ok, errors = super().validate_configuration()
        if not self.config.api_key:
            errors.append("Gemini cloud adapter requires a credential reference")
        return (len(errors) == 0 and ok, errors)
