"""ComfyUI provider adapter for async image and video workflow generation."""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.adapters.base import (
    CapabilityReport,
    HealthCheckResult,
    ModelInfo,
    ProviderConfig,
    ProviderError,
    ResourceProvider,
    UnsupportedOperationError,
)
from app.safety.ssrf import UnsafeURLError, validate_http_url


class ComfyUIAdapter(ResourceProvider):
    """Connects to ComfyUI (/system_stats, /prompt, /history/{id}, /view)."""

    provider_type = "comfyui"
    is_cloud = False
    default_health_path = "/system_stats"

    def __init__(
        self,
        config: ProviderConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        super().__init__(config)
        self._transport = transport
        self._poll_interval = poll_interval
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = dict(self.config.extra_headers)
            if self.config.api_key:
                headers["Authorization"] = f"Bearer {self.config.api_key}"
            self._client = httpx.AsyncClient(
                base_url=self.config.base_url.rstrip("/"),
                headers=headers,
                verify=self.config.tls_verify,
                timeout=httpx.Timeout(self.config.timeout_seconds, connect=10.0),
                transport=self._transport,
            )
        return self._client

    def validate_configuration(self) -> tuple[bool, list[str]]:
        try:
            validate_http_url(self.config.base_url, allow_private=True)
            return True, []
        except UnsafeURLError as exc:
            return False, [str(exc)]

    async def health_check(self) -> HealthCheckResult:
        started = time.perf_counter()
        target = self.config.health_url or self.default_health_path
        try:
            resp = await self._get_client().get(target, timeout=10.0)
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if resp.status_code >= 400:
                return HealthCheckResult(
                    healthy=False,
                    network_reachable=True,
                    backend_ready=False,
                    latency_ms=latency_ms,
                    error=f"ComfyUI health HTTP {resp.status_code}",
                )
            return HealthCheckResult(
                healthy=True,
                network_reachable=True,
                backend_ready=True,
                models_available=True,
                latency_ms=latency_ms,
                details={"endpoint": target},
            )
        except httpx.HTTPError as exc:
            return HealthCheckResult(
                healthy=False,
                network_reachable=False,
                backend_ready=False,
                error=f"ComfyUI unreachable: {exc}",
            )

    async def readiness_check(self) -> HealthCheckResult:
        return await self.health_check()

    async def list_models(self) -> list[ModelInfo]:
        try:
            resp = await self._get_client().get("/object_info/CheckpointLoaderSimple", timeout=10.0)
            if resp.status_code == 200:
                body = resp.json()
                ckpts = (
                    body.get("CheckpointLoaderSimple", {})
                    .get("input", {})
                    .get("required", {})
                    .get("ckpt_name", [[]])[0]
                )
                if isinstance(ckpts, list) and ckpts:
                    return [ModelInfo(id=str(name), owned_by="comfyui") for name in ckpts]
        except Exception:
            pass
        return [
            ModelInfo(id="comfyui-image", owned_by="comfyui", capabilities={"image_generation": True}),
            ModelInfo(id="comfyui-video", owned_by="comfyui", capabilities={"video_generation": True}),
        ]

    async def get_capabilities(self) -> CapabilityReport:
        models = [m.id for m in await self.list_models()]
        return CapabilityReport(
            provider_type=self.provider_type,
            streaming=False,
            image_generation=True,
            video_generation=True,
            discovered_models=models,
            raw={"endpoint": self.config.base_url},
        )

    async def create_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        raise UnsupportedOperationError("create_completion", self.provider_type)

    async def stream_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[str]:
        raise UnsupportedOperationError("stream_completion", self.provider_type)
        yield ""  # pragma: no cover

    async def generate_image(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return await self._run_workflow(payload, media_type="image", timeout_seconds=timeout_seconds)

    async def generate_video(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return await self._run_workflow(payload, media_type="video", timeout_seconds=timeout_seconds)

    async def _run_workflow(
        self,
        payload: dict[str, Any],
        *,
        media_type: str,
        timeout_seconds: float | None,
    ) -> dict[str, Any]:
        timeout = timeout_seconds or self.config.timeout_seconds
        client = self._get_client()
        workflow = payload.get("workflow") or {
            "prompt": payload.get("prompt", ""),
            "negative_prompt": payload.get("negative_prompt", ""),
            "media_type": media_type,
            "model": payload.get("model", ""),
        }
        try:
            submit = await client.post("/prompt", json={"prompt": workflow}, timeout=15.0)
            if submit.status_code >= 400:
                raise ProviderError(f"ComfyUI /prompt HTTP {submit.status_code}", status_code=submit.status_code)
            prompt_id = str(submit.json().get("prompt_id", ""))
            if not prompt_id:
                raise ProviderError("ComfyUI did not return prompt_id", retryable=False)

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                hist_resp = await client.get(f"/history/{prompt_id}", timeout=10.0)
                if hist_resp.status_code == 200:
                    hist = hist_resp.json()
                    entry = hist.get(prompt_id) if isinstance(hist, dict) else None
                    if isinstance(entry, dict) and entry.get("outputs"):
                        outputs = entry["outputs"]
                        for node_out in outputs.values():
                            if not isinstance(node_out, dict):
                                continue
                            items = node_out.get("videos") or node_out.get("gifs") or node_out.get("images") or []
                            if items:
                                first = items[0]
                                filename = first.get("filename", f"output.{'mp4' if media_type == 'video' else 'png'}")
                                view_resp = await client.get(
                                    "/view",
                                    params={
                                        "filename": filename,
                                        "subfolder": first.get("subfolder", ""),
                                        "type": first.get("type", "output"),
                                    },
                                    timeout=30.0,
                                )
                                view_resp.raise_for_status()
                                b64 = base64.b64encode(view_resp.content).decode("ascii")
                                return {
                                    "created": int(time.time()),
                                    "media_type": media_type,
                                    "data": [{"b64_json": b64, "filename": filename}],
                                }
                await asyncio.sleep(self._poll_interval)
            raise ProviderError("ComfyUI workflow timed out", error_code="timeout")
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI error: {exc}", error_code="network_error") from exc

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
