"""Deployment-level configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Deployment settings. Runtime configuration lives in the database."""

    model_config = SettingsConfigDict(
        env_prefix="ORCHESTRATOR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = Field(default="development")
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000, ge=1, le=65535)
    public_url: str = Field(default="http://localhost:8000")
    log_level: str = Field(default="INFO")
    log_format: str = Field(default="json")

    # Security & sessions
    secret_key: str = Field(default="dev-insecure-secret-key-change-me-in-production")
    cookie_secure: bool = Field(default=False)
    cookie_name: str = Field(default="orch_session")
    session_ttl_seconds: int = Field(default=86400, ge=60)
    auth_max_failures: int = Field(default=5, ge=1)
    auth_window_seconds: int = Field(default=300, ge=10)
    allow_local_login: bool = Field(default=True)

    # Generic OIDC SSO (Pocket ID, Authentik, Authelia, Keycloak, etc.)
    oidc_enabled: bool = Field(default=False)
    oidc_provider_name: str = Field(default="SSO")
    oidc_issuer_url: str = Field(default="")
    oidc_client_id: str = Field(default="")
    oidc_client_secret: str = Field(default="")
    oidc_redirect_uri: str = Field(default="")
    oidc_scopes: str = Field(default="openid profile email groups")
    oidc_groups_claim: str = Field(default="groups")
    oidc_admin_group: str = Field(default="")
    oidc_allowed_emails: str = Field(default="")
    oidc_default_scopes: str = Field(default="read,execute,control")
    oidc_tls_verify: bool = Field(default=True)

    # Initial admin bootstrap (only created when users table is empty)
    admin_username: str = Field(default="admin")
    admin_password: str = Field(default="change-me-local-admin-password")

    # Persistence & declarative config import
    database_backend: str = Field(default="sqlite")
    database_path: str = Field(default="./data/orchestrator.db")
    backup_dir: str = Field(default="./backups")
    backup_retention_count: int = Field(default=14, ge=1)
    bootstrap_config_dir: str = Field(default="")

    # Monitoring, routing & timeouts
    health_interval_seconds: float = Field(default=20.0, ge=1.0)
    queue_timeout_seconds: float = Field(default=30.0, ge=0.5)
    request_timeout_seconds: float = Field(default=120.0, ge=1.0)
    sse_heartbeat_seconds: float = Field(default=15.0, ge=1.0)
    sse_max_events: int = Field(default=5000, ge=100)
    job_worker_interval_seconds: float = Field(default=2.0, ge=0.2)

    # Mode controller
    mode_grace_period_seconds: int = Field(default=300, ge=0)

    # Workspaces, build blueprints, and optional read-only Docker proxy ops
    workspaces_dir: str = Field(default="./data/workspaces")
    scaffolds_dir: str = Field(default="./scaffolds")
    enable_workspace_exec: bool = Field(default=False)
    workspace_exec_allowlist: str = Field(
        default="pytest,python,python3,npm,node,npx,ruff,mypy,ls,cat,grep,find,git"
    )
    template_git_allowlist: str = Field(default="")
    docker_proxy_url: str = Field(default="")
    allow_approved_ops_actions: bool = Field(default=False)

    # Guardrails
    allow_cloud_providers: bool = Field(default=False)
    callback_allowlist: str = Field(default="")
    allow_private_callbacks: bool = Field(default=False)
    callback_secret: str = Field(default="")
    callback_timeout_seconds: float = Field(default=10.0, ge=1.0)
    log_prompts: bool = Field(default=False)
    verify_hostname: str = Field(default="")

    # Frontend static bundle directory
    frontend_dist_dir: str = Field(default="./frontend/dist")

    # Background loops toggle (tests can disable automatic polling if desired)
    enable_background_tasks: bool = Field(default=True)

    @property
    def resolved_verify_hostname(self) -> str:
        if self.verify_hostname.strip():
            return self.verify_hostname.strip()
        from urllib.parse import urlparse

        return urlparse(self.public_url).hostname or "localhost"

    @property
    def resolved_oidc_redirect_uri(self) -> str:
        if self.oidc_redirect_uri.strip():
            return self.oidc_redirect_uri.strip()
        return f"{self.public_url.rstrip('/')}/api/auth/oidc/callback"

    @property
    def oidc_allowed_email_set(self) -> set[str]:
        return {item.strip().lower() for item in self.oidc_allowed_emails.split(",") if item.strip()}

    @property
    def oidc_default_scope_list(self) -> list[str]:
        return [item.strip().lower() for item in self.oidc_default_scopes.split(",") if item.strip()]

    @property
    def callback_allowlist_items(self) -> list[str]:
        return [item.strip().lower() for item in self.callback_allowlist.split(",") if item.strip()]

    @property
    def workspace_exec_allowlist_items(self) -> set[str]:
        return {
            item.strip().lower()
            for item in self.workspace_exec_allowlist.split(",")
            if item.strip()
        }

    @property
    def template_git_allowlist_items(self) -> list[str]:
        return [
            item.strip().lower()
            for item in self.template_git_allowlist.split(",")
            if item.strip()
        ]

    @property
    def workspaces_path(self) -> Path:
        return Path(self.workspaces_dir)

    @property
    def scaffolds_path(self) -> Path:
        return Path(self.scaffolds_dir)

    @property
    def db_file(self) -> Path:
        return Path(self.database_path)

    @property
    def backup_path(self) -> Path:
        return Path(self.backup_dir)

    @property
    def is_production(self) -> bool:
        return self.env.lower() == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
