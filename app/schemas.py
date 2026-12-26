"""Canonical enums, state machines, and shared domain schemas."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


class ResourceState(StrEnum):
    CONFIGURED = "CONFIGURED"
    VALIDATING = "VALIDATING"
    UNKNOWN = "UNKNOWN"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    PAUSED = "PAUSED"
    DRAINING = "DRAINING"
    DISABLED = "DISABLED"


class NetworkLocation(StrEnum):
    LOCAL_DOCKER = "local_docker"
    HOST = "host"
    LAN = "lan"
    REMOTE_PRIVATE = "remote_private"
    VPN = "vpn"
    TAILSCALE = "tailscale"  # Legacy alias kept for backwards compatibility
    CLOUD = "cloud"


class JobState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    PAUSED = "PAUSED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"
    RETRYING = "RETRYING"
    BLOCKED = "BLOCKED"


class PipelineState(StrEnum):
    DRAFT = "DRAFT"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    PAUSED = "PAUSED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"
    RETRYING = "RETRYING"
    BLOCKED = "BLOCKED"


class OrchestratorMode(StrEnum):
    DAILY_SCHEDULE = "DAILY_SCHEDULE"
    PROJECT_MODE = "PROJECT_MODE"


class PermissionScope(StrEnum):
    READ = "read"
    EXECUTE = "execute"
    CONTROL = "control"
    ADMIN = "admin"


# Explicit state-machine transition maps (hard-coded and tested per Section 9.1).

RESOURCE_TRANSITIONS: dict[ResourceState, frozenset[ResourceState]] = {
    ResourceState.CONFIGURED: frozenset(
        {ResourceState.VALIDATING, ResourceState.DISABLED}
    ),
    ResourceState.VALIDATING: frozenset(
        {
            ResourceState.CONFIGURED,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.DISABLED,
        }
    ),
    ResourceState.UNKNOWN: frozenset(
        {
            ResourceState.VALIDATING,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.PAUSED,
            ResourceState.DRAINING,
            ResourceState.DISABLED,
        }
    ),
    ResourceState.HEALTHY: frozenset(
        {
            ResourceState.VALIDATING,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.PAUSED,
            ResourceState.DRAINING,
            ResourceState.DISABLED,
        }
    ),
    ResourceState.DEGRADED: frozenset(
        {
            ResourceState.VALIDATING,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.PAUSED,
            ResourceState.DRAINING,
            ResourceState.DISABLED,
        }
    ),
    ResourceState.UNAVAILABLE: frozenset(
        {
            ResourceState.VALIDATING,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.PAUSED,
            ResourceState.DRAINING,
            ResourceState.DISABLED,
        }
    ),
    ResourceState.PAUSED: frozenset(
        {
            ResourceState.VALIDATING,
            ResourceState.UNKNOWN,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.DRAINING,
            ResourceState.DISABLED,
        }
    ),
    ResourceState.DRAINING: frozenset(
        {
            ResourceState.PAUSED,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
            ResourceState.DISABLED,
            ResourceState.VALIDATING,
        }
    ),
    ResourceState.DISABLED: frozenset(
        {
            ResourceState.VALIDATING,
            ResourceState.CONFIGURED,
            ResourceState.UNKNOWN,
            ResourceState.HEALTHY,
            ResourceState.DEGRADED,
            ResourceState.UNAVAILABLE,
        }
    ),
}

JOB_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.QUEUED: frozenset(
        {JobState.RUNNING, JobState.PAUSED, JobState.CANCELED, JobState.BLOCKED, JobState.FAILED}
    ),
    JobState.RUNNING: frozenset(
        {
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELED,
            JobState.RETRYING,
            JobState.PAUSED,
            JobState.WAITING,
            JobState.BLOCKED,
        }
    ),
    JobState.WAITING: frozenset(
        {JobState.QUEUED, JobState.RUNNING, JobState.PAUSED, JobState.CANCELED, JobState.FAILED}
    ),
    JobState.PAUSED: frozenset(
        {JobState.QUEUED, JobState.RUNNING, JobState.CANCELED, JobState.FAILED}
    ),
    JobState.RETRYING: frozenset(
        {JobState.QUEUED, JobState.RUNNING, JobState.FAILED, JobState.CANCELED, JobState.PAUSED}
    ),
    JobState.BLOCKED: frozenset({JobState.QUEUED, JobState.PAUSED, JobState.CANCELED, JobState.FAILED}),
    JobState.FAILED: frozenset({JobState.RETRYING, JobState.QUEUED, JobState.CANCELED}),
    JobState.CANCELED: frozenset({JobState.RETRYING, JobState.QUEUED}),
    JobState.SUCCEEDED: frozenset(),
}

PIPELINE_TRANSITIONS: dict[PipelineState, frozenset[PipelineState]] = {
    PipelineState.DRAFT: frozenset({PipelineState.QUEUED, PipelineState.CANCELED}),
    PipelineState.QUEUED: frozenset(
        {PipelineState.RUNNING, PipelineState.PAUSED, PipelineState.CANCELED, PipelineState.BLOCKED}
    ),
    PipelineState.RUNNING: frozenset(
        {
            PipelineState.SUCCEEDED,
            PipelineState.FAILED,
            PipelineState.CANCELED,
            PipelineState.RETRYING,
            PipelineState.PAUSED,
            PipelineState.WAITING,
            PipelineState.BLOCKED,
        }
    ),
    PipelineState.WAITING: frozenset(
        {
            PipelineState.RUNNING,
            PipelineState.QUEUED,
            PipelineState.PAUSED,
            PipelineState.CANCELED,
            PipelineState.FAILED,
        }
    ),
    PipelineState.PAUSED: frozenset(
        {PipelineState.QUEUED, PipelineState.RUNNING, PipelineState.CANCELED, PipelineState.FAILED}
    ),
    PipelineState.RETRYING: frozenset(
        {PipelineState.QUEUED, PipelineState.RUNNING, PipelineState.FAILED, PipelineState.CANCELED}
    ),
    PipelineState.BLOCKED: frozenset(
        {PipelineState.QUEUED, PipelineState.RUNNING, PipelineState.PAUSED, PipelineState.CANCELED, PipelineState.FAILED}
    ),
    PipelineState.FAILED: frozenset({PipelineState.RETRYING, PipelineState.QUEUED, PipelineState.CANCELED}),
    PipelineState.CANCELED: frozenset({PipelineState.RETRYING, PipelineState.QUEUED}),
    PipelineState.SUCCEEDED: frozenset(),
}


class InvalidStateTransitionError(ValueError):
    """Raised when a requested state-machine transition is not permitted."""


def assert_transition(
    table: dict[Any, frozenset[Any]],
    current: Any,
    target: Any,
    entity: str = "entity",
) -> None:
    """Validate that current -> target is an allowed transition."""
    if current == target:
        return
    allowed = table.get(current, frozenset())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Invalid {entity} state transition: {current} -> {target}"
        )


def validate_resource_transition(current: ResourceState, target: ResourceState) -> None:
    assert_transition(RESOURCE_TRANSITIONS, current, target, "resource")


def validate_job_transition(current: JobState, target: JobState) -> None:
    assert_transition(JOB_TRANSITIONS, current, target, "job")


def validate_pipeline_transition(current: PipelineState, target: PipelineState) -> None:
    assert_transition(PIPELINE_TRANSITIONS, current, target, "pipeline")


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class Principal(BaseModel):
    """Authenticated caller identity passed through API and MCP layers."""

    id: str
    name: str
    actor_type: str  # "user" | "api_key" | "mcp"
    scopes: list[PermissionScope]
    credential_id: str | None = None

    def has_scope(self, required: PermissionScope) -> bool:
        if PermissionScope.ADMIN in self.scopes:
            return True
        if required == PermissionScope.READ:
            return any(
                s in self.scopes
                for s in (
                    PermissionScope.READ,
                    PermissionScope.EXECUTE,
                    PermissionScope.CONTROL,
                    PermissionScope.ADMIN,
                )
            )
        return required in self.scopes
