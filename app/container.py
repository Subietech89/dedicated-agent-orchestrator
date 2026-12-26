"""Application service container wiring all provider-neutral components together."""

from __future__ import annotations

from typing import Any

from app.adapters.registry import AdapterRegistry
from app.audit.service import AuditService
from app.auth.local import LocalIdentityProvider
from app.callbacks.base import HttpCallbackProvider
from app.config import Settings
from app.database.sqlite import SQLitePersistenceBackend
from app.gateway.router import DeterministicRouter
from app.gateway.service import GatewayService
from app.jobs.service import JobService
from app.models.service import ModelRegistryService
from app.modes.controller import ModeController
from app.pipelines.personas import PersonaService
from app.pipelines.runner import PipelineRunner
from app.resources.monitor import HealthMonitor
from app.resources.service import ResourceService
from app.safety.crypto import SecretCipher
from app.safety.policies import CloudRoutingPolicy
from app.safety.redaction import get_redactor
from app.schedules.scheduler import SchedulerService
from app.workers.events import EventBus


class AppContainer:
    """Owns lifecycle and dependency wiring for the entire orchestrator control plane."""

    def __init__(self, settings: Settings, *, transport_factory: Any = None) -> None:
        self.settings = settings
        get_redactor().register(settings.secret_key)

        self.db = SQLitePersistenceBackend(
            settings.database_path,
            default_backup_dir=settings.backup_dir,
        )
        self.cipher = SecretCipher(settings.secret_key)
        self.audit = AuditService(self.db)
        self.events = EventBus(
            self.db,
            max_events=settings.sse_max_events,
            heartbeat_seconds=settings.sse_heartbeat_seconds,
        )
        self.identity = LocalIdentityProvider(
            self.db,
            session_ttl_seconds=settings.session_ttl_seconds,
            max_failures=settings.auth_max_failures,
            window_seconds=settings.auth_window_seconds,
        )
        self.registry = AdapterRegistry()
        self.cloud_policy = CloudRoutingPolicy(allow_cloud_global=settings.allow_cloud_providers)
        get_redactor().register(settings.callback_secret)
        self.callbacks = HttpCallbackProvider(
            allowlist=settings.callback_allowlist_items,
            allow_private=settings.allow_private_callbacks,
            callback_secret=settings.callback_secret,
            timeout_seconds=settings.callback_timeout_seconds,
        )
        self.resources = ResourceService(
            self.db,
            self.registry,
            self.cipher,
            self.audit,
            self.events,
            transport_factory=transport_factory,
        )
        self.health_monitor = HealthMonitor(
            self.resources,
            self.events,
            interval_seconds=settings.health_interval_seconds,
        )
        self.models = ModelRegistryService(self.db, self.audit)
        self.router = DeterministicRouter(self.registry, self.cloud_policy)
        self.gateway = GatewayService(
            self.resources,
            self.models,
            self.router,
            self.events,
            default_queue_timeout=settings.queue_timeout_seconds,
            default_request_timeout=settings.request_timeout_seconds,
            log_prompts=settings.log_prompts,
        )
        self.mode = ModeController(
            self.db,
            self.audit,
            self.events,
            default_grace_period_seconds=settings.mode_grace_period_seconds,
        )
        self.jobs = JobService(self.db, self.mode, self.audit, self.events)
        self.scheduler = SchedulerService(self.db, self.mode, self.jobs, self.audit, self.events)
        self.personas = PersonaService(self.db)
        self.pipelines = PipelineRunner(
            self.db,
            self.gateway,
            self.personas,
            self.mode,
            self.audit,
            self.events,
        )

    async def startup(self) -> None:
        await self.db.initialize()
        await self.db.migrate(backup_dir=self.settings.backup_dir)
        await self.identity.ensure_bootstrap_admin(
            self.settings.admin_username,
            self.settings.admin_password,
        )
        await self.personas.seed_defaults()
        await self.mode.initialize()
        # Recover orphaned RUNNING jobs & pipelines from prior crash/restart
        await self.jobs.recover_on_startup()
        await self.pipelines.recover_on_startup()
        # Seed default [Home] and [Work] workspaces
        for ws_id, name, tag, allow_cloud in (
            ("ws_home", "Home", "[Home]", 0),
            ("ws_work", "Work", "[Work]", 0),
        ):
            existing = await self.db.get("workspaces", ws_id)
            if existing is None:
                from app.schemas import utc_now_iso

                now = utc_now_iso()
                await self.db.save(
                    "workspaces",
                    {
                        "id": ws_id,
                        "name": name,
                        "tag": tag,
                        "description": f"Default {name} workspace boundary",
                        "allow_cloud": allow_cloud,
                        "created_at": now,
                        "updated_at": now,
                    },
                )

        if self.settings.enable_background_tasks:
            await self.health_monitor.start()
            await self.mode.start()
            await self.scheduler.start()

    async def shutdown(self) -> None:
        await self.scheduler.stop()
        await self.mode.stop()
        await self.health_monitor.stop()
        await self.db.close()
