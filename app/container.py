"""Application service container wiring all provider-neutral & Workspace Studio components."""

from __future__ import annotations

from typing import Any

from app.adapters.registry import AdapterRegistry
from app.audit.service import AuditService
from app.auth.local import LocalIdentityProvider
from app.auth.oidc import OIDCProvider
from app.callbacks.base import HttpCallbackProvider
from app.config import Settings
from app.config_io.service import ConfigImportService
from app.database.sqlite import SQLitePersistenceBackend
from app.gateway.router import DeterministicRouter
from app.gateway.service import GatewayService
from app.jobs.service import JobService
from app.jobs.worker import JobWorker
from app.media.service import MediaService
from app.models.service import ModelRegistryService
from app.modes.controller import ModeController
from app.ops.diagnostics import OpsDiagnosticsService
from app.ops.knowledge import KnowledgeService
from app.pipelines.personas import PersonaService
from app.pipelines.runner import PipelineRunner
from app.resources.monitor import HealthMonitor
from app.resources.service import ResourceService
from app.safety.crypto import SecretCipher
from app.safety.policies import CloudRoutingPolicy
from app.safety.redaction import get_redactor
from app.schedules.scheduler import SchedulerService
from app.templates.service import TemplateService
from app.workers.events import EventBus
from app.workspaces.agent import WorkspaceAgentRuntime
from app.workspaces.files import WorkspaceFileManager


class AppContainer:
    """Owns lifecycle and dependency wiring for the entire orchestrator control plane."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport_factory: Any = None,
        docker_proxy_transport: Any = None,
        callback_transport: Any = None,
        oidc_transport: Any = None,
    ) -> None:
        self.settings = settings
        get_redactor().register(settings.secret_key)
        get_redactor().register(settings.callback_secret)
        get_redactor().register(settings.oidc_client_secret)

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
        self.oidc = OIDCProvider(
            self.db,
            self.identity,
            settings,
            transport=oidc_transport,
        )
        self.registry = AdapterRegistry()
        self.cloud_policy = CloudRoutingPolicy(allow_cloud_global=settings.allow_cloud_providers)
        self.callbacks = HttpCallbackProvider(
            allowlist=settings.callback_allowlist_items,
            allow_private=settings.allow_private_callbacks,
            callback_secret=settings.callback_secret,
            timeout_seconds=settings.callback_timeout_seconds,
            transport=callback_transport,
            db=self.db,
            audit=self.audit,
            events=self.events,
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
        self.jobs = JobService(
            self.db,
            self.mode,
            self.audit,
            self.events,
            callbacks=self.callbacks,
        )
        self.scheduler = SchedulerService(self.db, self.mode, self.jobs, self.audit, self.events)
        self.personas = PersonaService(self.db)
        self.pipelines = PipelineRunner(
            self.db,
            self.gateway,
            self.personas,
            self.mode,
            self.audit,
            self.events,
            callbacks=self.callbacks,
        )
        self.job_worker = JobWorker(
            self.db,
            self.jobs,
            self.gateway,
            self.pipelines,
            self.mode,
            interval_seconds=settings.job_worker_interval_seconds,
        )
        self.config_io = ConfigImportService(
            self.db,
            self.resources,
            self.models,
            self.personas,
            self.scheduler,
            self.pipelines,
            self.audit,
        )
        self.workspace_files = WorkspaceFileManager(self.db, settings.workspaces_dir)
        self.templates = TemplateService(
            self.db,
            settings.scaffolds_dir,
            self.audit,
            git_allowlist=settings.template_git_allowlist_items,
        )
        self.knowledge = KnowledgeService(self.db, self.audit)
        self.ops = OpsDiagnosticsService(
            self.db,
            self.audit,
            self.events,
            docker_proxy_url=settings.docker_proxy_url,
            allow_approved_actions=settings.allow_approved_ops_actions,
            transport=docker_proxy_transport,
        )
        self.media = MediaService(
            self.resources,
            self.router,
            self.workspace_files,
            self.mode,
            self.events,
            default_queue_timeout=settings.queue_timeout_seconds,
        )
        self.workspace_agent = WorkspaceAgentRuntime(
            db=self.db,
            files=self.workspace_files,
            templates=self.templates,
            gateway=self.gateway,
            media=self.media,
            personas=self.personas,
            pipelines=self.pipelines,
            knowledge=self.knowledge,
            ops=self.ops,
            mode=self.mode,
            audit=self.audit,
            events=self.events,
            enable_exec=settings.enable_workspace_exec,
            exec_allowlist=settings.workspace_exec_allowlist_items,
        )

    async def startup(self) -> None:
        await self.db.initialize()
        await self.db.migrate(backup_dir=self.settings.backup_dir)
        await self.identity.ensure_bootstrap_admin(
            self.settings.admin_username,
            self.settings.admin_password,
        )
        await self.personas.seed_defaults()
        await self.templates.seed_builtins()
        await self.mode.initialize()
        self.workspace_files.root_dir.mkdir(parents=True, exist_ok=True)
        await self.jobs.recover_on_startup()
        await self.pipelines.recover_on_startup()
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

        if self.settings.bootstrap_config_dir.strip():
            await self.config_io.import_directory(self.settings.bootstrap_config_dir.strip())

        if self.settings.enable_background_tasks:
            await self.health_monitor.start()
            await self.mode.start()
            await self.scheduler.start()
            await self.job_worker.start()

    async def shutdown(self) -> None:
        await self.job_worker.stop()
        await self.scheduler.stop()
        await self.mode.stop()
        await self.health_monitor.stop()
        await self.db.close()
