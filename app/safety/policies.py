"""Security policies: cloud opt-in and read-only infrastructure guardrails."""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas import NetworkLocation


class PolicyViolationError(PermissionError):
    """Raised when an action violates a hard safety policy."""


@dataclass
class CloudRoutingPolicy:
    """Enforces that cloud providers are opt-in and prohibited for sensitive workloads."""

    allow_cloud_global: bool = False
    allowed_cloud_providers: frozenset[str] = frozenset()

    def is_resource_allowed(
        self,
        *,
        provider_type: str,
        network_location: NetworkLocation | str,
        is_cloud_provider: bool,
        workspace_allow_cloud: bool = False,
        request_allow_cloud: bool | None = None,
    ) -> tuple[bool, str]:
        is_cloud = is_cloud_provider or str(network_location) == NetworkLocation.CLOUD.value
        if not is_cloud:
            return True, "local_or_private_resource"

        if not self.allow_cloud_global:
            return False, "cloud_disabled_globally"

        if self.allowed_cloud_providers and provider_type.lower() not in {
            p.lower() for p in self.allowed_cloud_providers
        }:
            return False, f"cloud_provider_not_allowlisted:{provider_type}"

        if request_allow_cloud is False:
            return False, "cloud_disallowed_by_request"

        if not workspace_allow_cloud and request_allow_cloud is not True:
            return False, "cloud_disallowed_for_workspace"

        return True, "cloud_explicitly_allowed"


class InfrastructureGuardrail:
    """Explicitly forbids automatic mutation of network/host infrastructure (Section 2.4 & 9.4)."""

    PROTECTED_SYSTEMS = (
        "tailscale",
        "cloudflare",
        "dns",
        "caddy",
        "unbound",
        "opnsense",
        "omada",
        "vlan",
        "dhcp",
        "router",
        "firewall",
        "docker_socket",
        "host_filesystem",
    )

    @classmethod
    def check_mutation(cls, target: str, approved: bool = False) -> None:
        norm = target.strip().lower()
        if norm in cls.PROTECTED_SYSTEMS and not approved:
            raise PolicyViolationError(
                f"Automatic mutation of protected infrastructure '{target}' is forbidden. "
                "Generate advisory instructions or require explicit human approval."
            )
