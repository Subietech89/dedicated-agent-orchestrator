"""Optional cloud provider adapters (disabled by default via CloudRoutingPolicy)."""

from __future__ import annotations

from app.adapters.openaicompatible import OpenAICompatibleAdapter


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
    """Optional Anthropic cloud adapter stub (OpenAI-compatible proxy or Phase 8 native)."""

    provider_type = "anthropic"
    is_cloud = True
    default_health_path = "/v1/models"

    def validate_configuration(self) -> tuple[bool, list[str]]:
        ok, errors = super().validate_configuration()
        if not self.config.api_key:
            errors.append("Anthropic cloud adapter requires a credential reference")
        return (len(errors) == 0 and ok, errors)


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
