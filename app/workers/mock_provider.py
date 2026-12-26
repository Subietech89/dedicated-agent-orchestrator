"""Standalone mock AI provider server covering all Section 28 failure & streaming scenarios.

Run directly with:
    uvicorn app.workers.mock_provider:app --host 0.0.0.0 --port 8081
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel


@dataclass
class MockProviderState:
    name: str = "mock-node"
    mode: str = "healthy"
    # Supported modes: healthy | slow | timeout | offline | auth_fail | model_not_found
    #                  partial_failure | capacity_exhaustion
    models: list[str] = field(default_factory=lambda: ["local-coder-7b", "mock-general"])
    expected_api_key: str | None = None
    delay_seconds: float = 0.0
    max_in_flight: int = 10
    in_flight: int = 0
    partial_fail_after_chunks: int = 2
    request_count: int = 0
    response_prefix: str = "[mock]"


class MockConfigUpdate(BaseModel):
    mode: str | None = None
    models: list[str] | None = None
    expected_api_key: str | None = None
    delay_seconds: float | None = None
    max_in_flight: int | None = None
    partial_fail_after_chunks: int | None = None
    response_prefix: str | None = None


def create_mock_provider_app(initial_state: MockProviderState | None = None) -> FastAPI:
    mock_app = FastAPI(title="Mock AI Provider", version="0.1.0")
    state = initial_state or MockProviderState()
    mock_app.state.mock_state = state

    def _check_auth(authorization: str | None) -> None:
        if state.mode == "auth_fail":
            raise HTTPException(status_code=401, detail={"error": {"message": "Simulated auth failure"}})
        if state.expected_api_key:
            expected = f"Bearer {state.expected_api_key}"
            if authorization != expected:
                raise HTTPException(status_code=401, detail={"error": {"message": "Invalid bearer token"}})

    def _check_online() -> None:
        if state.mode == "offline":
            raise HTTPException(status_code=503, detail={"error": {"message": "Mock provider offline"}})

    @mock_app.get("/_mock/status")
    async def mock_status() -> dict[str, Any]:
        return {
            "name": state.name,
            "mode": state.mode,
            "models": state.models,
            "in_flight": state.in_flight,
            "request_count": state.request_count,
            "delay_seconds": state.delay_seconds,
            "max_in_flight": state.max_in_flight,
        }

    @mock_app.post("/_mock/config")
    async def update_config(update: MockConfigUpdate) -> dict[str, Any]:
        if update.mode is not None:
            state.mode = update.mode
        if update.models is not None:
            state.models = list(update.models)
        if update.expected_api_key is not None:
            state.expected_api_key = update.expected_api_key or None
        if update.delay_seconds is not None:
            state.delay_seconds = update.delay_seconds
        if update.max_in_flight is not None:
            state.max_in_flight = update.max_in_flight
        if update.partial_fail_after_chunks is not None:
            state.partial_fail_after_chunks = update.partial_fail_after_chunks
        if update.response_prefix is not None:
            state.response_prefix = update.response_prefix
        return await mock_status()

    @mock_app.post("/_mock/reset")
    async def reset_config() -> dict[str, Any]:
        state.mode = "healthy"
        state.delay_seconds = 0.0
        state.max_in_flight = 10
        state.in_flight = 0
        state.request_count = 0
        state.expected_api_key = None
        state.models = ["local-coder-7b", "mock-general"]
        state.partial_fail_after_chunks = 2
        return await mock_status()

    @mock_app.get("/health")
    async def mock_health() -> dict[str, Any]:
        _check_online()
        return {"status": "ok", "service": "mock-provider", "mode": state.mode}

    @mock_app.get("/readyz")
    async def localai_readyz(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _check_online()
        _check_auth(authorization)
        return {"status": "ready"}

    @mock_app.get("/api/version")
    async def ollama_version(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _check_online()
        _check_auth(authorization)
        return {"version": "0.5.0-mock"}

    @mock_app.get("/api/tags")
    async def ollama_tags(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _check_online()
        _check_auth(authorization)
        return {
            "models": [
                {
                    "name": model,
                    "details": {"family": "mock", "parameter_size": "7B"},
                }
                for model in state.models
            ]
        }

    @mock_app.get("/v1/models")
    async def list_models(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _check_online()
        _check_auth(authorization)
        return {
            "object": "list",
            "data": [
                {"id": m, "object": "model", "owned_by": state.name}
                for m in state.models
            ],
        }

    @mock_app.post("/v1/chat/completions")
    async def chat_completions(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> Any:
        _check_online()
        _check_auth(authorization)
        body = await request.json()
        model = str(body.get("model", ""))
        stream = bool(body.get("stream", False))
        messages = body.get("messages", [])
        last_user = ""
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("content"):
                last_user = str(msg["content"])
                break

        if state.mode == "model_not_found" or model not in state.models:
            raise HTTPException(
                status_code=404,
                detail={"error": {"message": f"Model '{model}' not found"}},
            )
        if state.mode == "capacity_exhaustion" or state.in_flight >= state.max_in_flight:
            raise HTTPException(
                status_code=429,
                detail={"error": {"message": "Mock capacity exhausted"}},
            )
        if state.mode == "timeout":
            await asyncio.sleep(state.delay_seconds or 5.0)
            raise HTTPException(status_code=504, detail={"error": {"message": "Timed out"}})

        state.in_flight += 1
        state.request_count += 1
        try:
            if state.delay_seconds > 0:
                await asyncio.sleep(state.delay_seconds)
            elif state.mode == "slow":
                await asyncio.sleep(0.3)

            reply_text = (
                f"{state.response_prefix} node={state.name} model={model} "
                f"reply: {last_user[:120]}"
            )
            completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
            created = int(time.time())

            if stream:
                async def _event_stream() -> AsyncIterator[bytes]:
                    words = reply_text.split(" ")
                    try:
                        for idx, word in enumerate(words):
                            if state.mode == "partial_failure" and idx >= state.partial_fail_after_chunks:
                                raise RuntimeError("Simulated mid-stream failure")
                            chunk = {
                                "id": completion_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": (word + " ") if idx < len(words) - 1 else word},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                            yield f"data: {json.dumps(chunk)}\n\n".encode()
                            await asyncio.sleep(0.01)
                        final = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": model,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        }
                        yield f"data: {json.dumps(final)}\n\n".encode()
                        yield b"data: [DONE]\n\n"
                    finally:
                        state.in_flight = max(0, state.in_flight - 1)

                return StreamingResponse(_event_stream(), media_type="text/event-stream")

            # Structured handoff-friendly reply if asked for JSON handoff
            if "handoff_report" in last_user.lower() or "json" in last_user.lower() and "what_changed" in last_user.lower():
                reply_text = json.dumps(
                    {
                        "what_changed": f"Completed step via {state.name}",
                        "files_changed": ["app/example.py"],
                        "handoff_report": f"Baton pass completed cleanly by {state.name} using {model}.",
                        "pass_fail": "PASS",
                        "open_issues": [],
                        "recommended_next_action": "Proceed to next pipeline step.",
                    }
                )

            result = {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": reply_text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 16, "total_tokens": 28},
            }
            return JSONResponse(result)
        finally:
            if not stream:
                state.in_flight = max(0, state.in_flight - 1)

    # Valid 1x1 cyan PNG for offline image generation tests
    _MOCK_PNG_B64 = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    _MOCK_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    _comfy_jobs: dict[str, dict[str, Any]] = {}

    @mock_app.post("/v1/images/generations")
    async def mock_images(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        _check_online()
        _check_auth(authorization)
        body = await request.json()
        if state.delay_seconds > 0:
            await asyncio.sleep(state.delay_seconds)
        state.request_count += 1
        return JSONResponse(
            {
                "created": int(time.time()),
                "data": [
                    {
                        "b64_json": _MOCK_PNG_B64,
                        "revised_prompt": str(body.get("prompt", "")),
                    }
                ],
            }
        )

    @mock_app.get("/system_stats")
    async def comfy_stats() -> dict[str, Any]:
        _check_online()
        return {"system": {"comfyui_version": "mock-1.0"}}

    @mock_app.post("/prompt")
    async def comfy_prompt(request: Request) -> dict[str, Any]:
        _check_online()
        body = await request.json()
        pid = f"comfy-{uuid.uuid4().hex[:8]}"
        media_type = body.get("prompt", {}).get("media_type", "image") if isinstance(body.get("prompt"), dict) else "image"
        ext = "mp4" if media_type == "video" else "png"
        _comfy_jobs[pid] = {
            "media_type": media_type,
            "filename": f"{pid}.{ext}",
        }
        return {"prompt_id": pid}

    @mock_app.get("/history/{prompt_id}")
    async def comfy_history(prompt_id: str) -> dict[str, Any]:
        job = _comfy_jobs.get(prompt_id)
        if not job:
            return {}
        key = "videos" if job["media_type"] == "video" else "images"
        return {
            prompt_id: {
                "outputs": {
                    "node_1": {
                        key: [{"filename": job["filename"], "subfolder": "", "type": "output"}]
                    }
                }
            }
        }

    @mock_app.get("/view")
    async def comfy_view(filename: str = "out.png") -> Any:
        from fastapi.responses import Response

        if filename.endswith(".mp4"):
            return Response(content=_MOCK_MP4_BYTES, media_type="video/mp4")
        import base64

        return Response(content=base64.b64decode(_MOCK_PNG_B64), media_type="image/png")

    return mock_app


app = create_mock_provider_app()
