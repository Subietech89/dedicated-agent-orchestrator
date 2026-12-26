"""LM Studio provider adapter."""

from __future__ import annotations

from app.adapters.base import CapabilityReport
from app.adapters.openaicompatible import OpenAICompatibleAdapter


class LMStudioAdapter(OpenAICompatibleAdapter):
    """Connects to LM Studio local server (/v1/models and /v1/chat/completions)."""

    provider_type = "lmstudio"
    is_cloud = False
    default_health_path = "/v1/models"

    async def get_capabilities(self) -> CapabilityReport:
        report = await super().get_capabilities()
        report.provider_type = self.provider_type
        report.streaming = True
        return report
