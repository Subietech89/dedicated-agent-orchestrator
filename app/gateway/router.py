"""Deterministic router with per-resource concurrency & single-GPU-slot enforcement (Section 12.3)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from app.adapters.registry import AdapterRegistry
from app.safety.policies import CloudRoutingPolicy
from app.schemas import ResourceState


class RoutingError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 503, error_code: str = "no_eligible_resource") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class QueueTimeoutError(RoutingError):
    def __init__(self, message: str = "Timed out waiting for available resource capacity") -> None:
        super().__init__(message, status_code=429, error_code="queue_timeout")


@dataclass
class ResourceUsage:
    active_requests: int = 0
    active_gpu_slots: int = 0
    peak_requests: int = 0
    total_served: int = 0


@dataclass
class RoutingCandidate:
    resource: dict[str, Any]
    target_model: str
    reason: str
    preferred_rank: int = 0


@dataclass
class SlotLease:
    resource: dict[str, Any]
    target_model: str
    reason: str
    uses_gpu_slot: bool
    acquired_at: float = field(default_factory=time.monotonic)


class DeterministicRouter:
    """Selects eligible resources deterministically and coordinates concurrency/GPU slots."""

    def __init__(
        self,
        registry: AdapterRegistry,
        cloud_policy: CloudRoutingPolicy,
    ) -> None:
        self.registry = registry
        self.cloud_policy = cloud_policy
        self._usage: dict[str, ResourceUsage] = {}
        self._cond = asyncio.Condition()
        self._queued_count = 0

    @property
    def queued_count(self) -> int:
        return self._queued_count

    def usage_snapshot(self) -> dict[str, dict[str, int]]:
        return {
            rid: {
                "active_requests": u.active_requests,
                "active_gpu_slots": u.active_gpu_slots,
                "peak_requests": u.peak_requests,
                "total_served": u.total_served,
            }
            for rid, u in self._usage.items()
        }

    def select_candidates(
        self,
        *,
        resources: list[dict[str, Any]],
        models: list[dict[str, Any]],
        requested_model: str,
        alias: dict[str, Any] | None = None,
        workload_class: str = "project",
        required_capabilities: list[str] | None = None,
        workspace_allow_cloud: bool = False,
        request_allow_cloud: bool | None = None,
        exclude_resource_ids: set[str] | None = None,
    ) -> list[RoutingCandidate]:
        target_model = alias["target_model"] if alias and alias.get("enabled") else requested_model
        req_caps = set(required_capabilities or [])
        if alias:
            req_caps.update(alias.get("required_capabilities", []))
        preferred_ids = list(alias.get("preferred_resource_ids", [])) if alias else []
        fallback_ids = list(alias.get("fallback_resource_ids", [])) if alias else []
        excluded = exclude_resource_ids or set()

        # Map resources serving target_model
        model_map: dict[str, dict[str, Any]] = {}
        for m in models:
            if m.get("enabled") and m.get("provider_model_name") == target_model:
                model_map[str(m["resource_id"])] = m

        candidates: list[RoutingCandidate] = []
        for res in resources:
            rid = str(res["id"])
            if rid in excluded:
                continue
            if not res.get("enabled") or res.get("paused"):
                continue
            state = str(res.get("state", ""))
            if state not in (ResourceState.HEALTHY.value, ResourceState.DEGRADED.value):
                continue

            # Must expose the target model (either in models table or supported_models list)
            model_entry = model_map.get(rid)
            if model_entry is None and target_model not in res.get("supported_models", []):
                continue

            # Workload eligibility check
            if workload_class == "background" and not res.get("background_eligible", True):
                continue
            if workload_class == "project" and not res.get("project_eligible", True):
                continue

            # Cloud opt-in policy check
            is_cloud = self.registry.is_cloud_provider(str(res["provider_type"]))
            allowed, cloud_reason = self.cloud_policy.is_resource_allowed(
                provider_type=str(res["provider_type"]),
                network_location=str(res["network_location"]),
                is_cloud_provider=is_cloud,
                workspace_allow_cloud=workspace_allow_cloud,
                request_allow_cloud=request_allow_cloud,
            )
            if not allowed:
                continue

            # Required capabilities check against observed capabilities
            obs = res.get("observed_capabilities") or {}
            if any(not obs.get(cap) for cap in req_caps):
                continue

            # Preferred/fallback rank bonus (0 = preferred, 1 = normal, 2 = explicit fallback)
            if rid in preferred_ids:
                pref_rank = 0
            elif rid in fallback_ids:
                pref_rank = 2
            else:
                pref_rank = 1

            reason = (
                f"model={target_model}, priority={res['priority']}, "
                f"state={state}, policy={cloud_reason}"
            )
            candidates.append(
                RoutingCandidate(
                    resource=res,
                    target_model=target_model,
                    reason=reason,
                    preferred_rank=pref_rank,
                )
            )

        # Deterministic sort: preferred rank ASC, priority DESC, active_requests ASC, id ASC
        candidates.sort(
            key=lambda c: (
                c.preferred_rank,
                -int(c.resource.get("priority", 50)),
                self._usage.get(str(c.resource["id"]), ResourceUsage()).active_requests,
                str(c.resource["id"]),
            )
        )
        return candidates

    def _has_capacity(self, res: dict[str, Any]) -> bool:
        rid = str(res["id"])
        usage = self._usage.get(rid, ResourceUsage())
        max_req = max(1, int(res.get("max_concurrent_requests", 1)))
        if usage.active_requests >= max_req:
            return False
        gpu_limit = int(res.get("gpu_slot_limit", 0))
        if res.get("is_gpu") and gpu_limit > 0 and usage.active_gpu_slots >= gpu_limit:
            return False
        return True

    async def acquire_slot(
        self,
        candidates: list[RoutingCandidate],
        *,
        queue_timeout_seconds: float = 30.0,
    ) -> SlotLease:
        if not candidates:
            raise RoutingError(
                "No eligible resource available for the requested model and capabilities",
                status_code=404,
                error_code="model_not_available",
            )

        deadline = time.monotonic() + queue_timeout_seconds
        async with self._cond:
            waited = False
            try:
                while True:
                    # Pick highest-priority candidate with least active load that has capacity
                    ready = [c for c in candidates if self._has_capacity(c.resource)]
                    if ready:
                        ready.sort(
                            key=lambda c: (
                                c.preferred_rank,
                                -int(c.resource.get("priority", 50)),
                                self._usage.get(str(c.resource["id"]), ResourceUsage()).active_requests,
                                str(c.resource["id"]),
                            )
                        )
                        chosen = ready[0]
                        rid = str(chosen.resource["id"])
                        usage = self._usage.setdefault(rid, ResourceUsage())
                        usage.active_requests += 1
                        uses_gpu = bool(
                            chosen.resource.get("is_gpu")
                            and int(chosen.resource.get("gpu_slot_limit", 0)) > 0
                        )
                        if uses_gpu:
                            usage.active_gpu_slots += 1
                        usage.peak_requests = max(usage.peak_requests, usage.active_requests)
                        usage.total_served += 1
                        reason = chosen.reason + (
                            ", queued=true" if waited else ", queued=false"
                        ) + (f", gpu_slot={usage.active_gpu_slots}/{chosen.resource.get('gpu_slot_limit')}" if uses_gpu else "")
                        return SlotLease(
                            resource=chosen.resource,
                            target_model=chosen.target_model,
                            reason=reason,
                            uses_gpu_slot=uses_gpu,
                        )

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise QueueTimeoutError(
                            f"Timed out after {queue_timeout_seconds:.1f}s waiting for capacity"
                        )
                    if not waited:
                        waited = True
                        self._queued_count += 1
                    try:
                        await asyncio.wait_for(self._cond.wait(), timeout=remaining)
                    except TimeoutError as exc:
                        raise QueueTimeoutError(
                            f"Timed out after {queue_timeout_seconds:.1f}s waiting for capacity"
                        ) from exc
            finally:
                if waited:
                    self._queued_count = max(0, self._queued_count - 1)

    async def release_slot(self, lease: SlotLease) -> None:
        async with self._cond:
            rid = str(lease.resource["id"])
            usage = self._usage.get(rid)
            if usage is not None:
                usage.active_requests = max(0, usage.active_requests - 1)
                if lease.uses_gpu_slot:
                    usage.active_gpu_slots = max(0, usage.active_gpu_slots - 1)
            self._cond.notify_all()
