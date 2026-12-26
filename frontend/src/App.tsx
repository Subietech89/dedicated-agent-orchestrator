import React, { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch } from "./api";
import { AddResourceWizard } from "./components/AddResourceWizard";
import { WorkspaceStudio } from "./components/WorkspaceStudio";
import type {
  AuditRecord,
  AuthProvidersInfo,
  BackupRecord,
  CallbackDeliveryRecord,
  ContinuitySummary,
  CredentialItem,
  EventItem,
  HandoffRecord,
  JobRecord,
  ModeStatus,
  ModelAliasRecord,
  ModelRecord,
  PersonaRecord,
  PipelineRecord,
  ProviderCredentialItem,
  ResourceRecord,
  ScheduleRecord
} from "./types";

type TabId =
  | "overview"
  | "resources"
  | "models"
  | "jobs"
  | "pipelines"
  | "schedules"
  | "personas"
  | "logs"
  | "settings"
  | "network";

const ALL_SCOPES = ["read", "execute", "control", "admin"] as const;
const badgeClass = (state: string) => `badge badge-${state.toLowerCase()}`;

interface DraftPipelineStep {
  name: string;
  persona: string;
  model: string;
  requires_human_approval: boolean;
}

const DEFAULT_PIPELINE_STEPS: DraftPipelineStep[] = [
  { name: "Architect", persona: "Architect", model: "", requires_human_approval: false },
  { name: "Coder", persona: "Coder", model: "", requires_human_approval: false },
  { name: "Reviewer", persona: "Reviewer", model: "", requires_human_approval: false },
  { name: "Tester", persona: "Tester", model: "", requires_human_approval: false }
];

export const App: React.FC = () => {
  const [authChecked, setAuthChecked] = useState(false);
  const [user, setUser] = useState<{ id: string; name: string; scopes: string[] } | null>(null);
  const [loginUser, setLoginUser] = useState("admin");
  const [loginPass, setLoginPass] = useState("");
  const [loginErr, setLoginErr] = useState<string | null>(null);

  const [appView, setAppView] = useState<"studio" | "control">("studio");
  const [tab, setTab] = useState<TabId>("overview");
  const [workspaceFilter, setWorkspaceFilter] = useState<string>("");
  const [bannerErr, setBannerErr] = useState<string | null>(null);
  const [bannerOk, setBannerOk] = useState<string | null>(null);
  const [sseStatus, setSseStatus] = useState<"connected" | "reconnecting" | "polling">("reconnecting");

  const [mode, setMode] = useState<ModeStatus | null>(null);
  const [resources, setResources] = useState<ResourceRecord[]>([]);
  const [models, setModels] = useState<ModelRecord[]>([]);
  const [aliases, setAliases] = useState<ModelAliasRecord[]>([]);
  const [availableModels, setAvailableModels] = useState<Array<{ id: string; owned_by: string; resources: string[] }>>([]);
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [queueSummary, setQueueSummary] = useState<Record<string, number>>({});
  const [pipelines, setPipelines] = useState<PipelineRecord[]>([]);
  const [summaries, setSummaries] = useState<ContinuitySummary[]>([]);
  const [handoffs, setHandoffs] = useState<HandoffRecord[]>([]);
  const [schedules, setSchedules] = useState<ScheduleRecord[]>([]);
  const [personas, setPersonas] = useState<PersonaRecord[]>([]);
  const [audit, setAudit] = useState<AuditRecord[]>([]);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [apiKeys, setApiKeys] = useState<CredentialItem[]>([]);
  const [mcpCreds, setMcpCreds] = useState<CredentialItem[]>([]);
  const [providerCreds, setProviderCreds] = useState<ProviderCredentialItem[]>([]);
  const [backups, setBackups] = useState<BackupRecord[]>([]);
  const [backupDir, setBackupDir] = useState<string>("");
  const [callbacks, setCallbacks] = useState<CallbackDeliveryRecord[]>([]);
  const [authProviders, setAuthProviders] = useState<AuthProvidersInfo | null>(null);
  const [importText, setImportText] = useState("");
  const [importDryRun, setImportDryRun] = useState(true);
  const [importResult, setImportResult] = useState<Record<string, unknown> | null>(null);
  const [issuedSecret, setIssuedSecret] = useState<string | null>(null);

  // Resource wizard & inline edit
  const [showWizard, setShowWizard] = useState(false);
  const [editingResId, setEditingResId] = useState<string | null>(null);
  const [editRes, setEditRes] = useState<{
    display_name: string;
    base_url: string;
    priority: number;
    max_concurrent_requests: number;
    gpu_slot_limit: number;
    auth_ref: string;
    project_eligible: boolean;
    background_eligible: boolean;
  } | null>(null);

  // Model alias form
  const [aliasName, setAliasName] = useState("");
  const [aliasTarget, setAliasTarget] = useState("");
  const [aliasPreferred, setAliasPreferred] = useState("");
  const [aliasFallback, setAliasFallback] = useState("");
  const [aliasDesc, setAliasDesc] = useState("");

  // Pipeline launch form with customizable steps
  const [newPipeName, setNewPipeName] = useState("");
  const [newPipeBrief, setNewPipeBrief] = useState("");
  const [newPipeWorkspace, setNewPipeWorkspace] = useState("[Home]");
  const [newPipeCallback, setNewPipeCallback] = useState("");
  const [draftSteps, setDraftSteps] = useState<DraftPipelineStep[]>(DEFAULT_PIPELINE_STEPS);

  // Schedule form
  const [schedName, setSchedName] = useState("");
  const [schedExpr, setSchedExpr] = useState("300");
  const [schedType, setSchedType] = useState("interval");
  const [schedWorkspace, setSchedWorkspace] = useState("[Home]");
  const [schedPriority, setSchedPriority] = useState(20);
  const [schedModes, setSchedModes] = useState<string[]>(["DAILY_SCHEDULE"]);

  // Persona form
  const [personaId, setPersonaId] = useState("");
  const [personaName, setPersonaName] = useState("");
  const [personaRole, setPersonaRole] = useState("");
  const [personaModel, setPersonaModel] = useState("");
  const [personaTimeout, setPersonaTimeout] = useState(120);
  const [personaPrompt, setPersonaPrompt] = useState("");

  // Credentials forms
  const [newKeyName, setNewKeyName] = useState("cli-client");
  const [newKeyScopes, setNewKeyScopes] = useState<string[]>(["read", "execute"]);
  const [newMcpName, setNewMcpName] = useState("agy-mcp");
  const [newMcpScopes, setNewMcpScopes] = useState<string[]>(["read", "execute", "control"]);
  const [provRef, setProvRef] = useState("");
  const [provSecret, setProvSecret] = useState("");
  const [provDesc, setProvDesc] = useState("");

  // Network verify (dynamic hostname, no hardcoded personal domain)
  const [netHost, setNetHost] = useState<string>(() => window.location.hostname || "localhost");
  const [netResult, setNetResult] = useState<Record<string, unknown> | null>(null);

  const lastEventIdRef = useRef<number>(0);
  const isAdmin = Boolean(user?.scopes.includes("admin"));

  const refreshAll = useCallback(async () => {
    try {
      const wsQuery = workspaceFilter ? `?workspace=${encodeURIComponent(workspaceFilter)}` : "";
      const [modeRes, resRes, modRes, jobRes, pipRes, contRes, schRes, perRes, audRes, evtRes, setRes, cbRes] =
        await Promise.all([
          apiFetch<ModeStatus>("/api/mode"),
          apiFetch<{ items: ResourceRecord[] }>("/api/resources"),
          apiFetch<{
            items: ModelRecord[];
            available: Array<{ id: string; owned_by: string; resources: string[] }>;
            aliases: ModelAliasRecord[];
          }>("/api/models"),
          apiFetch<{ items: JobRecord[]; queue: Record<string, number> }>("/api/jobs"),
          apiFetch<{ items: PipelineRecord[] }>(`/api/pipelines${wsQuery}`),
          apiFetch<{ summaries: ContinuitySummary[]; recent_handoffs: HandoffRecord[] }>(`/api/continuity${wsQuery}`),
          apiFetch<{ items: ScheduleRecord[] }>("/api/schedules"),
          apiFetch<{ items: PersonaRecord[] }>("/api/personas"),
          apiFetch<{ items: AuditRecord[] }>("/api/audit?limit=60"),
          apiFetch<{ items: EventItem[] }>("/api/events/history?limit=80"),
          apiFetch<{ verify_hostname?: string }>("/api/settings"),
          apiFetch<{ items: CallbackDeliveryRecord[] }>("/api/callbacks?limit=50")
        ]);
      setMode(modeRes);
      setResources(resRes.items);
      setModels(modRes.items);
      setAvailableModels(modRes.available);
      setAliases(modRes.aliases || []);
      setJobs(jobRes.items);
      setQueueSummary(jobRes.queue);
      setPipelines(pipRes.items);
      setSummaries(contRes.summaries);
      setHandoffs(contRes.recent_handoffs);
      setSchedules(schRes.items);
      setPersonas(perRes.items);
      setAudit(audRes.items);
      setEvents(evtRes.items);
      setCallbacks(cbRes.items || []);
      if (setRes.verify_hostname && setRes.verify_hostname !== "localhost") {
        setNetHost((prev) => (prev === "localhost" ? setRes.verify_hostname || prev : prev));
      }
      if (evtRes.items.length > 0) {
        lastEventIdRef.current = Math.max(lastEventIdRef.current, evtRes.items[evtRes.items.length - 1].id);
      }
      if (user?.scopes.includes("admin")) {
        const [k, m, p, b] = await Promise.all([
          apiFetch<{ items: CredentialItem[] }>("/api/auth/api-keys"),
          apiFetch<{ items: CredentialItem[] }>("/api/auth/mcp-credentials"),
          apiFetch<{ items: ProviderCredentialItem[] }>("/api/resources/credentials"),
          apiFetch<{ backup_dir: string; items: BackupRecord[] }>("/api/backups")
        ]);
        setApiKeys(k.items);
        setMcpCreds(m.items);
        setProviderCreds(p.items);
        setBackups(b.items);
        setBackupDir(b.backup_dir);
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setUser(null);
      }
    }
  }, [workspaceFilter, user]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const oidcErr = params.get("oidc_error");
    if (oidcErr) {
      setLoginErr(oidcErr);
      window.history.replaceState({}, document.title, window.location.pathname);
    }
    apiFetch<AuthProvidersInfo>("/api/auth/providers")
      .then((info) => setAuthProviders(info))
      .catch(() => setAuthProviders(null));
    apiFetch<{ id: string; name: string; scopes: string[] }>("/api/auth/me")
      .then((u) => setUser(u))
      .catch(() => setUser(null))
      .finally(() => setAuthChecked(true));
  }, []);

  useEffect(() => {
    if (!user) return;
    refreshAll();
    const pollId = window.setInterval(refreshAll, 15000);
    return () => window.clearInterval(pollId);
  }, [user, refreshAll]);

  useEffect(() => {
    if (!user) return;
    let source: EventSource | null = null;
    try {
      const qs = lastEventIdRef.current ? `?last_event_id=${lastEventIdRef.current}` : "";
      source = new EventSource(`/api/events${qs}`, { withCredentials: true });
      source.onopen = () => setSseStatus("connected");
      source.onerror = () => setSseStatus("reconnecting");
      const handleMsg = (ev: MessageEvent) => {
        try {
          const parsed = JSON.parse(ev.data) as EventItem;
          lastEventIdRef.current = Math.max(lastEventIdRef.current, parsed.id || 0);
          setEvents((prev) => [...prev.slice(-149), parsed]);
          if (
            parsed.event_type.startsWith("mode.") ||
            parsed.event_type.startsWith("resource.") ||
            parsed.event_type.startsWith("pipeline.") ||
            parsed.event_type.startsWith("schedule.") ||
            parsed.event_type.startsWith("callback.")
          ) {
            refreshAll();
          }
        } catch {
          // ignore non-json
        }
      };
      [
        "mode.changed", "resource.created", "resource.updated", "resource.validated", "resource.activated",
        "resource.paused", "resource.resumed", "resource.health_changed", "gateway.routed",
        "job.created", "job.succeeded", "job.failed", "pipeline.created", "pipeline.step_completed",
        "pipeline.succeeded", "pipeline.failed", "pipeline.paused", "handoff.posted", "schedule.triggered",
        "callback.delivered", "callback.failed"
      ].forEach((t) => source?.addEventListener(t, handleMsg));
    } catch {
      setSseStatus("polling");
    }
    return () => {
      source?.close();
    };
  }, [user, refreshAll]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginErr(null);
    try {
      const res = await apiFetch<{ user: { id: string; username: string; scopes: string[] } }>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username: loginUser, password: loginPass })
      });
      setUser({ id: res.user.id, name: res.user.username, scopes: res.user.scopes });
      setLoginPass("");
    } catch (err) {
      setLoginErr(err instanceof Error ? err.message : "Login failed");
    }
  };

  const handleLogout = async () => {
    await apiFetch("/api/auth/logout", { method: "POST" }).catch(() => undefined);
    setUser(null);
  };

  const toggleMode = async () => {
    if (!mode) return;
    const next = mode.current_mode === "DAILY_SCHEDULE" ? "PROJECT_MODE" : "DAILY_SCHEDULE";
    setBannerErr(null);
    try {
      const updated = await apiFetch<ModeStatus>("/api/mode", {
        method: "POST",
        body: JSON.stringify({ mode: next, manual_override: next === "PROJECT_MODE", reason: "dashboard toggle" })
      });
      setMode(updated);
      setBannerOk(`Switched to ${next}`);
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Mode switch failed");
    }
  };

  const resourceAction = async (id: string, action: string) => {
    setBannerErr(null);
    try {
      await apiFetch(`/api/resources/${id}/${action}`, { method: "POST" });
      setBannerOk(`Resource ${action} succeeded`);
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : `Failed to ${action}`);
    }
  };

  const startEditResource = (r: ResourceRecord) => {
    setEditingResId(r.id);
    setEditRes({
      display_name: r.display_name,
      base_url: r.base_url,
      priority: r.priority,
      max_concurrent_requests: r.max_concurrent_requests,
      gpu_slot_limit: r.gpu_slot_limit,
      auth_ref: r.auth_ref || "",
      project_eligible: r.project_eligible,
      background_eligible: r.background_eligible
    });
  };

  const saveEditResource = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingResId || !editRes) return;
    setBannerErr(null);
    try {
      await apiFetch(`/api/resources/${editingResId}`, {
        method: "PATCH",
        body: JSON.stringify({
          ...editRes,
          auth_ref: editRes.auth_ref || null
        })
      });
      setEditingResId(null);
      setEditRes(null);
      setBannerOk("Resource settings updated");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Update failed");
    }
  };

  const toggleModel = async (m: ModelRecord) => {
    try {
      await apiFetch(`/api/models/${m.id}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: !m.enabled })
      });
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Failed to toggle model");
    }
  };

  const saveAlias = async (e: React.FormEvent) => {
    e.preventDefault();
    setBannerErr(null);
    try {
      await apiFetch("/api/models/aliases", {
        method: "POST",
        body: JSON.stringify({
          alias: aliasName,
          target_model: aliasTarget,
          preferred_resource_ids: aliasPreferred.split(",").map((s) => s.trim()).filter(Boolean),
          fallback_resource_ids: aliasFallback.split(",").map((s) => s.trim()).filter(Boolean),
          description: aliasDesc,
          enabled: true
        })
      });
      setAliasName("");
      setAliasTarget("");
      setAliasPreferred("");
      setAliasFallback("");
      setAliasDesc("");
      setBannerOk("Model alias saved");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Failed to save alias");
    }
  };

  const deleteAlias = async (alias: string) => {
    await apiFetch(`/api/models/aliases/${encodeURIComponent(alias)}`, { method: "DELETE" });
    await refreshAll();
  };

  const submitPipeline = async (e: React.FormEvent) => {
    e.preventDefault();
    setBannerErr(null);
    try {
      await apiFetch("/api/pipelines", {
        method: "POST",
        body: JSON.stringify({
          name: newPipeName,
          brief: newPipeBrief,
          workspace: newPipeWorkspace,
          callback_url: newPipeCallback.trim() || undefined,
          steps: draftSteps.map((s) => ({
            name: s.name || s.persona,
            persona: s.persona,
            model: s.model || null,
            requires_human_approval: s.requires_human_approval
          }))
        })
      });
      setNewPipeName("");
      setNewPipeBrief("");
      setNewPipeCallback("");
      setBannerOk("Pipeline launched (PROJECT_MODE active)");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Failed to launch pipeline");
    }
  };

  const pipelineAction = async (id: string, action: string) => {
    try {
      await apiFetch(`/api/pipelines/${id}/${action}`, { method: "POST" });
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : `Pipeline ${action} failed`);
    }
  };

  const jobAction = async (id: string, action: string) => {
    try {
      await apiFetch(`/api/jobs/${id}/${action}`, { method: "POST" });
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : `Job ${action} failed`);
    }
  };

  const retryCallback = async (deliveryId: string) => {
    setBannerErr(null);
    try {
      const res = await apiFetch<{ status: string }>(`/api/callbacks/${deliveryId}/retry`, { method: "POST" });
      setBannerOk(`Callback retry result: ${res.status}`);
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Callback retry failed");
    }
  };

  const saveSchedule = async (e: React.FormEvent) => {
    e.preventDefault();
    setBannerErr(null);
    try {
      await apiFetch("/api/schedules", {
        method: "POST",
        body: JSON.stringify({
          name: schedName,
          expression: schedExpr,
          expression_type: schedType,
          workspace: schedWorkspace,
          priority: schedPriority,
          allowed_modes: schedModes,
          target_type: "job",
          enabled: true
        })
      });
      setSchedName("");
      setBannerOk("Schedule created");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Schedule creation failed");
    }
  };

  const toggleSchedule = async (s: ScheduleRecord) => {
    await apiFetch(`/api/schedules/${s.id}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled: !s.enabled })
    });
    await refreshAll();
  };

  const triggerSchedule = async (id: string) => {
    try {
      await apiFetch(`/api/schedules/${id}/trigger`, { method: "POST" });
      setBannerOk("Schedule triggered manually");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Trigger failed");
    }
  };

  const deleteSchedule = async (id: string) => {
    await apiFetch(`/api/schedules/${id}`, { method: "DELETE" });
    await refreshAll();
  };

  const savePersona = async (e: React.FormEvent) => {
    e.preventDefault();
    setBannerErr(null);
    try {
      await apiFetch("/api/personas", {
        method: "POST",
        body: JSON.stringify({
          id: personaId || undefined,
          name: personaName,
          role: personaRole || personaName,
          default_model: personaModel || null,
          timeout_seconds: personaTimeout,
          system_prompt: personaPrompt,
          read_only: true
        })
      });
      setPersonaId("");
      setPersonaName("");
      setPersonaRole("");
      setPersonaModel("");
      setPersonaPrompt("");
      setBannerOk("Persona saved");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Persona save failed");
    }
  };

  const editPersona = (p: PersonaRecord) => {
    setPersonaId(p.id);
    setPersonaName(p.name);
    setPersonaRole(p.role);
    setPersonaModel(p.default_model || "");
    setPersonaTimeout(p.timeout_seconds);
    setPersonaPrompt(p.system_prompt);
  };

  const toggleScope = (list: string[], scope: string, setter: (v: string[]) => void) => {
    setter(list.includes(scope) ? list.filter((x) => x !== scope) : [...list, scope]);
  };

  const issueCredential = async (type: "api" | "mcp") => {
    setIssuedSecret(null);
    setBannerErr(null);
    try {
      const path = type === "api" ? "/api/auth/api-keys" : "/api/auth/mcp-credentials";
      const name = type === "api" ? newKeyName : newMcpName;
      const scopes = type === "api" ? newKeyScopes : newMcpScopes;
      const res = await apiFetch<{ secret: string; key_prefix: string }>(path, {
        method: "POST",
        body: JSON.stringify({ name, scopes })
      });
      setIssuedSecret(`${type.toUpperCase()} secret (shown ONCE): ${res.secret}`);
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Credential creation failed");
    }
  };

  const rotateCredential = async (type: "api" | "mcp", id: string) => {
    setIssuedSecret(null);
    try {
      const path = type === "api" ? `/api/auth/api-keys/${id}/rotate` : `/api/auth/mcp-credentials/${id}/rotate`;
      const res = await apiFetch<{ secret: string }>(path, { method: "POST" });
      setIssuedSecret(`Rotated ${type.toUpperCase()} secret (shown ONCE): ${res.secret}`);
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Rotation failed");
    }
  };

  const revokeCredential = async (type: "api" | "mcp", id: string) => {
    const path = type === "api" ? `/api/auth/api-keys/${id}/revoke` : `/api/auth/mcp-credentials/${id}/revoke`;
    await apiFetch(path, { method: "POST" });
    await refreshAll();
  };

  const saveProviderCred = async (e: React.FormEvent) => {
    e.preventDefault();
    setBannerErr(null);
    try {
      await apiFetch("/api/resources/credentials", {
        method: "POST",
        body: JSON.stringify({ ref: provRef, secret_value: provSecret, description: provDesc })
      });
      setProvRef("");
      setProvSecret("");
      setProvDesc("");
      setBannerOk("Encrypted provider credential stored");
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Failed to store provider credential");
    }
  };

  const deleteProviderCred = async (ref: string) => {
    await apiFetch(`/api/resources/credentials/${encodeURIComponent(ref)}`, { method: "DELETE" });
    await refreshAll();
  };

  const createBackupNow = async () => {
    setBannerErr(null);
    try {
      const res = await apiFetch<{ backup_path: string }>("/api/backups", { method: "POST" });
      setBannerOk(`Backup created: ${res.backup_path}`);
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Backup failed");
    }
  };

  const exportConfig = async () => {
    try {
      const data = await apiFetch<Record<string, unknown>>("/api/settings/export");
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "orchestrator-config-export.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Export failed");
    }
  };

  const handleImportFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        setImportText(reader.result);
      }
    };
    reader.readAsText(file);
  };

  const runConfigImport = async () => {
    setBannerErr(null);
    setImportResult(null);
    try {
      const res = await apiFetch<Record<string, unknown>>("/api/settings/import", {
        method: "POST",
        body: JSON.stringify({
          content: importText,
          format: "auto",
          dry_run: importDryRun,
          auto_start_pipelines: false,
          skip_existing_pipelines: true
        })
      });
      setImportResult(res);
      setBannerOk(importDryRun ? "Dry-run validation succeeded" : "Configuration imported");
      if (!importDryRun) {
        await refreshAll();
      }
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Config import failed");
    }
  };

  const runNetworkVerify = async () => {
    try {
      const res = await apiFetch<Record<string, unknown>>("/api/network/verify", {
        method: "POST",
        body: JSON.stringify({ hostname: netHost })
      });
      setNetResult(res);
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Verification failed");
    }
  };

  if (!authChecked) {
    return <div className="login-screen"><div className="mono muted">Initializing control plane...</div></div>;
  }

  if (!user) {
    return (
      <div className="login-screen">
        <form className="login-card" onSubmit={handleLogin}>
          <div className="brand" style={{ marginBottom: "1rem" }}>
            <span className="brand-dot" />
            <div>
              <h1>Dedicated Agent Orchestrator</h1>
              <div className="brand-sub">{window.location.host}</div>
            </div>
          </div>
          {loginErr && <div className="error-banner">{loginErr}</div>}
          {authProviders?.oidc.enabled && (
            <div style={{ marginBottom: "0.9rem" }}>
              <a
                href={authProviders.oidc.login_url}
                className="primary"
                style={{
                  display: "block",
                  width: "100%",
                  textAlign: "center",
                  textDecoration: "none",
                  padding: "0.6rem 0.9rem",
                  borderRadius: "6px",
                  boxSizing: "border-box"
                }}
              >
                Sign in with {authProviders.oidc.provider_name}
              </a>
              {(authProviders.local_enabled ?? true) && (
                <div className="muted mono" style={{ textAlign: "center", marginTop: "0.75rem", fontSize: "0.78rem" }}>
                  — or local admin login —
                </div>
              )}
            </div>
          )}
          {(authProviders?.local_enabled ?? true) && (
            <>
              <div className="field" style={{ marginBottom: "0.7rem" }}>
                <label>Username</label>
                <input value={loginUser} onChange={(e) => setLoginUser(e.target.value)} autoComplete="username" />
              </div>
              <div className="field" style={{ marginBottom: "0.9rem" }}>
                <label>Password</label>
                <input type="password" value={loginPass} onChange={(e) => setLoginPass(e.target.value)} autoComplete="current-password" />
              </div>
              <button className="primary" style={{ width: "100%" }} type="submit">Authenticate</button>
            </>
          )}
        </form>
      </div>
    );
  }

  const healthyCount = resources.filter((r) => r.state === "HEALTHY" && r.enabled && !r.paused).length;
  const activePipelines = pipelines.filter((p) => ["RUNNING", "QUEUED", "WAITING"].includes(p.state)).length;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          <div>
            <h1>Agent Orchestrator</h1>
            <div className="brand-sub">
              SSE: <span style={{ color: sseStatus === "connected" ? "var(--green)" : "var(--amber)" }}>{sseStatus}</span> · {user.name}
            </div>
          </div>
        </div>
        <div className="topbar-controls">
          <div className="view-switcher">
            <button className={appView === "studio" ? "active" : ""} onClick={() => setAppView("studio")}>
              Workspace Studio
            </button>
            <button className={appView === "control" ? "active" : ""} onClick={() => setAppView("control")}>
              Control Plane
            </button>
          </div>
          <button
            className={mode?.current_mode === "PROJECT_MODE" ? "mode-project" : "mode-daily"}
            onClick={toggleMode}
            title={mode?.current_mode === "PROJECT_MODE" ? "Click to mark done and resume Home AI" : "Click to pause Home AI and take full resources"}
          >
            {mode?.current_mode === "PROJECT_MODE"
              ? `Home AI: PAUSED${mode.idle_seconds_remaining != null ? ` (${mode.idle_seconds_remaining}s)` : ""}${mode.preempted_background_count ? ` · ${mode.preempted_background_count} queued` : ""}`
              : "Home AI: ACTIVE"}
          </button>
          {appView === "control" && (
            <select style={{ width: "auto" }} value={workspaceFilter} onChange={(e) => setWorkspaceFilter(e.target.value)}>
              <option value="">All Workspaces</option>
              <option value="[Home]">[Home]</option>
              <option value="[Work]">[Work]</option>
            </select>
          )}
          <button onClick={refreshAll}>Refresh</button>
          <button onClick={handleLogout}>Logout</button>
        </div>
      </header>

      {appView === "control" && (
        <nav className="nav-tabs">
          {([
            ["overview", "Where We Left Off"],
            ["resources", "Resources"],
            ["models", "Models & Aliases"],
            ["jobs", "Jobs & Queue"],
            ["pipelines", "Pipelines & Handoffs"],
            ["schedules", "Schedules"],
            ["personas", "Personas"],
            ["logs", "Live Logs"],
            ["settings", "Auth, Backups & Audit"],
            ["network", "Network Verify"]
          ] as Array<[TabId, string]>).map(([id, label]) => (
            <button key={id} className={`nav-tab ${tab === id ? "active" : ""}`} onClick={() => setTab(id)}>
              {label}
            </button>
          ))}
        </nav>
      )}

      <main className="main-content">
        {bannerErr && <div className="error-banner">{bannerErr}</div>}
        {bannerOk && <div className="success-banner">{bannerOk}</div>}

        {appView === "studio" ? (
          <WorkspaceStudio
            availableModels={availableModels}
            personas={personas}
            onRefreshParent={refreshAll}
          />
        ) : (
        <>
        <div className="stat-row">
          <div className="stat-card"><div className="stat-label">Healthy Nodes</div><div className="stat-value" style={{ color: "var(--green)" }}>{healthyCount}/{resources.length}</div></div>
          <div className="stat-card"><div className="stat-label">Available Models</div><div className="stat-value" style={{ color: "var(--cyan)" }}>{availableModels.length}</div></div>
          <div className="stat-card"><div className="stat-label">Queued Jobs</div><div className="stat-value" style={{ color: "var(--amber)" }}>{queueSummary.QUEUED || 0}</div></div>
          <div className="stat-card"><div className="stat-label">Active Pipelines</div><div className="stat-value" style={{ color: "var(--magenta)" }}>{activePipelines}</div></div>
        </div>

        {tab === "overview" && (
          <>
            <div className="panel">
              <h2>Where We Left Off</h2>
              {summaries.length === 0 ? (
                <p className="muted">No pipelines yet. Launch one in Pipelines & Handoffs to start tracking continuity.</p>
              ) : (
                <div className="grid-cards">
                  {summaries.map((s) => (
                    <div key={s.pipeline_id} className="stat-card">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <strong>{s.name}</strong>
                        <span className={badgeClass(s.state)}>{s.state}</span>
                      </div>
                      <div className="muted mono" style={{ marginTop: "0.25rem" }}>{s.workspace} · {s.completed_steps.length}/{s.total_steps} steps</div>
                      <p style={{ fontSize: "0.84rem" }}>{s.text}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="panel">
              <h2>Quick Resource Controls</h2>
              <div className="grid-cards">
                {resources.map((r) => (
                  <div key={r.id} className="stat-card">
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <strong>{r.display_name}</strong>
                      <span className={badgeClass(r.state)}>{r.state}</span>
                    </div>
                    <div className="muted mono">{r.provider_type} · priority {r.priority} · {r.network_location}</div>
                    <div className="btn-row">
                      {r.paused ? (
                        <button className="primary" onClick={() => resourceAction(r.id, "resume")}>Resume</button>
                      ) : (
                        <button onClick={() => resourceAction(r.id, "pause")}>Pause</button>
                      )}
                      <button onClick={() => resourceAction(r.id, "validate")}>Validate</button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </>
        )}

        {tab === "resources" && (
          <>
            <div style={{ marginBottom: "0.8rem" }}>
              <button className="primary" onClick={() => setShowWizard((v) => !v)}>
                {showWizard ? "Close Wizard" : "+ Add Remote Resource"}
              </button>
            </div>
            {showWizard && (
              <AddResourceWizard
                credentialRefs={providerCreds}
                onClose={() => setShowWizard(false)}
                onComplete={async () => {
                  setShowWizard(false);
                  await refreshAll();
                }}
              />
            )}
            <div className="grid-cards">
              {resources.map((r) => (
                <div key={r.id} className="panel">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <h3 style={{ margin: 0 }}>{r.display_name}</h3>
                    <span className={badgeClass(r.state)}>{r.state}</span>
                  </div>
                  <div className="mono muted" style={{ marginTop: "0.3rem" }}>
                    {r.provider_type} · {r.network_location} · {r.base_url}
                  </div>
                  <div className="muted" style={{ marginTop: "0.4rem" }}>
                    Priority: <strong className="mono">{r.priority}</strong> ·
                    Slots: <strong className="mono">{r.runtime_usage?.active_requests || 0}/{r.max_concurrent_requests}</strong> ·
                    GPU: <strong className="mono">{r.is_gpu ? `${r.runtime_usage?.active_gpu_slots || 0}/${r.gpu_slot_limit} (${r.declared_vram_gb || "?"}GB)` : "CPU"}</strong>
                  </div>
                  <div className="muted" style={{ marginTop: "0.3rem" }}>
                    Models: <span className="mono">{r.supported_models.join(", ") || "none discovered"}</span>
                    {r.auth_ref && <> · Cred ref: <span className="mono">{r.auth_ref}</span></>}
                  </div>
                  {r.last_error && <div className="error-banner" style={{ marginTop: "0.5rem" }}>{r.last_error}</div>}
                  <div className="btn-row">
                    <button onClick={() => resourceAction(r.id, "validate")}>Validate</button>
                    {!r.enabled && <button className="primary" onClick={() => resourceAction(r.id, "activate")}>Activate</button>}
                    {r.paused ? (
                      <button className="primary" onClick={() => resourceAction(r.id, "resume")}>Resume</button>
                    ) : (
                      <button onClick={() => resourceAction(r.id, "pause")}>Pause</button>
                    )}
                    <button onClick={() => resourceAction(r.id, "drain")}>Drain</button>
                    {isAdmin && <button onClick={() => startEditResource(r)}>Edit</button>}
                    <button className="danger" onClick={() => resourceAction(r.id, "disable")}>Disable</button>
                  </div>

                  {editingResId === r.id && editRes && (
                    <form onSubmit={saveEditResource} style={{ marginTop: "0.75rem", borderTop: "1px solid var(--border)", paddingTop: "0.75rem" }}>
                      <div className="form-grid">
                        <div className="field"><label>Display Name</label><input value={editRes.display_name} onChange={(e) => setEditRes({ ...editRes, display_name: e.target.value })} /></div>
                        <div className="field"><label>Base URL</label><input value={editRes.base_url} onChange={(e) => setEditRes({ ...editRes, base_url: e.target.value })} /></div>
                        <div className="field"><label>Priority</label><input type="number" value={editRes.priority} onChange={(e) => setEditRes({ ...editRes, priority: Number(e.target.value) })} /></div>
                        <div className="field"><label>Max Concurrent</label><input type="number" min={1} value={editRes.max_concurrent_requests} onChange={(e) => setEditRes({ ...editRes, max_concurrent_requests: Number(e.target.value) })} /></div>
                        <div className="field"><label>GPU Slots</label><input type="number" min={0} value={editRes.gpu_slot_limit} onChange={(e) => setEditRes({ ...editRes, gpu_slot_limit: Number(e.target.value) })} /></div>
                        <div className="field"><label>Auth Ref</label><input value={editRes.auth_ref} onChange={(e) => setEditRes({ ...editRes, auth_ref: e.target.value })} /></div>
                      </div>
                      <div className="btn-row">
                        <label className="checkbox-row"><input type="checkbox" checked={editRes.project_eligible} onChange={(e) => setEditRes({ ...editRes, project_eligible: e.target.checked })} /> Project eligible</label>
                        <label className="checkbox-row"><input type="checkbox" checked={editRes.background_eligible} onChange={(e) => setEditRes({ ...editRes, background_eligible: e.target.checked })} /> Background eligible</label>
                      </div>
                      <div className="btn-row">
                        <button className="primary" type="submit">Save</button>
                        <button type="button" onClick={() => { setEditingResId(null); setEditRes(null); }}>Cancel</button>
                      </div>
                    </form>
                  )}
                </div>
              ))}
            </div>
          </>
        )}

        {tab === "models" && (
          <>
            <div className="panel">
              <h2>Model Availability & Discovered Models</h2>
              <p className="muted">OpenAI endpoint <span className="mono">GET /v1/models</span> exposes only enabled models on healthy, active, unpaused nodes.</p>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Model</th><th>Resource</th><th>State</th><th>Enabled</th><th>Action</th></tr></thead>
                  <tbody>
                    {models.map((m) => (
                      <tr key={m.id}>
                        <td className="mono">{m.provider_model_name}</td>
                        <td>{m.resource_name || m.resource_id}</td>
                        <td><span className={badgeClass(m.resource_state || "UNKNOWN")}>{m.resource_state}</span></td>
                        <td>{m.enabled ? "YES" : "NO"}</td>
                        <td>
                          {isAdmin && (
                            <button onClick={() => toggleModel(m)}>
                              {m.enabled ? "Disable" : "Enable"}
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="panel">
              <h2>Model Aliases & Routing Rules</h2>
              {isAdmin && (
                <form onSubmit={saveAlias} style={{ marginBottom: "0.9rem" }}>
                  <div className="form-grid">
                    <div className="field"><label>Alias Name</label><input required value={aliasName} onChange={(e) => setAliasName(e.target.value)} placeholder="coder-fast" /></div>
                    <div className="field"><label>Target Model</label><input required value={aliasTarget} onChange={(e) => setAliasTarget(e.target.value)} placeholder="local-coder-7b" /></div>
                    <div className="field"><label>Preferred Resource IDs (comma-sep)</label><input value={aliasPreferred} onChange={(e) => setAliasPreferred(e.target.value)} placeholder="node-2" /></div>
                    <div className="field"><label>Fallback Resource IDs (comma-sep)</label><input value={aliasFallback} onChange={(e) => setAliasFallback(e.target.value)} placeholder="node-1" /></div>
                    <div className="field"><label>Description</label><input value={aliasDesc} onChange={(e) => setAliasDesc(e.target.value)} placeholder="Prefer gaming PC, fallback to LocalAI" /></div>
                  </div>
                  <div className="btn-row"><button className="primary" type="submit">Save Alias Rule</button></div>
                </form>
              )}
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Alias</th><th>Target Model</th><th>Preferred</th><th>Fallback</th><th>Action</th></tr></thead>
                  <tbody>
                    {aliases.map((a) => (
                      <tr key={a.alias}>
                        <td className="mono">{a.alias}</td>
                        <td className="mono">{a.target_model}</td>
                        <td className="mono muted">{a.preferred_resource_ids.join(", ") || "-"}</td>
                        <td className="mono muted">{a.fallback_resource_ids.join(", ") || "-"}</td>
                        <td>{isAdmin && <button className="danger" onClick={() => deleteAlias(a.alias)}>Delete</button>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}

        {tab === "jobs" && (
          <>
            <div className="panel">
              <h2>Active Jobs & Queue Status</h2>
              <div className="btn-row" style={{ marginBottom: "0.7rem" }}>
                {Object.entries(queueSummary).filter(([, c]) => c > 0).map(([s, c]) => (
                  <span key={s} className={badgeClass(s)}>{s}: {c}</span>
                ))}
              </div>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Job ID</th><th>Type</th><th>Class</th><th>Model</th><th>Resource</th><th>State</th><th>Actions</th></tr></thead>
                  <tbody>
                    {jobs.map((j) => (
                      <tr key={j.id}>
                        <td className="mono">{j.id}</td>
                        <td>{j.request_type}</td>
                        <td className="mono">{j.workload_class}</td>
                        <td className="mono">{j.requested_model || "-"}</td>
                        <td className="mono">{j.selected_resource_id || "-"}</td>
                        <td><span className={badgeClass(j.state)}>{j.state}</span></td>
                        <td>
                          <div className="btn-row" style={{ marginTop: 0 }}>
                            {j.state === "QUEUED" && <button onClick={() => jobAction(j.id, "pause")}>Pause</button>}
                            {j.state === "PAUSED" && <button onClick={() => jobAction(j.id, "resume")}>Resume</button>}
                            {["FAILED", "CANCELED"].includes(j.state) && <button onClick={() => jobAction(j.id, "retry")}>Retry</button>}
                            {["QUEUED", "PAUSED", "WAITING"].includes(j.state) && <button className="danger" onClick={() => jobAction(j.id, "cancel")}>Cancel</button>}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="panel">
              <h2>Webhook / Callback Deliveries</h2>
              <p className="muted">Persisted outbound deliveries for completed/failed jobs and pipelines (HMAC-signed when <span className="mono">ORCHESTRATOR_CALLBACK_SECRET</span> is set).</p>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>ID</th><th>Target</th><th>Event</th><th>Destination</th><th>Status</th><th>Attempts</th><th>HTTP</th><th>Error</th><th>Action</th></tr></thead>
                  <tbody>
                    {callbacks.length === 0 && (
                      <tr><td colSpan={9} className="muted">No callback deliveries recorded yet.</td></tr>
                    )}
                    {callbacks.map((c) => (
                      <tr key={c.delivery_id}>
                        <td className="mono">{c.delivery_id}</td>
                        <td className="mono">{c.target_type}:{c.target_id || "-"}</td>
                        <td className="mono">{c.event_type}</td>
                        <td className="mono muted">{c.destination_url}</td>
                        <td><span className={badgeClass(c.status === "delivered" ? "pass" : c.status === "failed" ? "fail" : c.status)}>{c.status}</span></td>
                        <td className="mono">{c.attempts}</td>
                        <td className="mono">{c.status_code ?? "-"}</td>
                        <td className="muted">{c.error || "-"}</td>
                        <td>
                          {c.status === "failed" && (
                            <button onClick={() => retryCallback(c.delivery_id)}>Retry</button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}

        {tab === "pipelines" && (
          <>
            <form className="panel" onSubmit={submitPipeline}>
              <h2>Launch Sequential Pipeline</h2>
              <div className="form-grid">
                <div className="field"><label>Pipeline Name</label><input required value={newPipeName} onChange={(e) => setNewPipeName(e.target.value)} placeholder="Feature X Build" /></div>
                <div className="field">
                  <label>Workspace</label>
                  <select value={newPipeWorkspace} onChange={(e) => setNewPipeWorkspace(e.target.value)}>
                    <option value="[Home]">[Home]</option>
                    <option value="[Work]">[Work]</option>
                  </select>
                </div>
                <div className="field">
                  <label>Callback URL (optional, allowlisted)</label>
                  <input value={newPipeCallback} onChange={(e) => setNewPipeCallback(e.target.value)} placeholder="https://automation.lan.example/webhook" />
                </div>
              </div>
              <div className="field" style={{ marginTop: "0.6rem" }}>
                <label>Project Brief</label>
                <textarea rows={2} value={newPipeBrief} onChange={(e) => setNewPipeBrief(e.target.value)} placeholder="Describe goals, acceptance criteria, and constraints..." />
              </div>

              <div style={{ marginTop: "0.75rem" }}>
                <div className="stat-label" style={{ marginBottom: "0.4rem" }}>Pipeline Steps (customize order, persona, model, approval gate)</div>
                {draftSteps.map((st, idx) => (
                  <div key={idx} className="form-grid" style={{ marginBottom: "0.45rem", alignItems: "end" }}>
                    <div className="field">
                      <label>Step {idx + 1} Label</label>
                      <input value={st.name} onChange={(e) => {
                        const copy = [...draftSteps];
                        copy[idx] = { ...st, name: e.target.value };
                        setDraftSteps(copy);
                      }} />
                    </div>
                    <div className="field">
                      <label>Persona</label>
                      <select value={st.persona} onChange={(e) => {
                        const copy = [...draftSteps];
                        copy[idx] = { ...st, persona: e.target.value };
                        setDraftSteps(copy);
                      }}>
                        {(personas.length ? personas.map((p) => p.name) : ["Architect", "Coder", "Reviewer", "Tester"]).map((name) => (
                          <option key={name} value={name}>{name}</option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label>Model Override (optional)</label>
                      <input value={st.model} placeholder="auto" onChange={(e) => {
                        const copy = [...draftSteps];
                        copy[idx] = { ...st, model: e.target.value };
                        setDraftSteps(copy);
                      }} />
                    </div>
                    <div className="btn-row" style={{ marginTop: 0 }}>
                      <label className="checkbox-row" style={{ paddingTop: 0 }}>
                        <input type="checkbox" checked={st.requires_human_approval} onChange={(e) => {
                          const copy = [...draftSteps];
                          copy[idx] = { ...st, requires_human_approval: e.target.checked };
                          setDraftSteps(copy);
                        }} /> Approval Gate
                      </label>
                      {draftSteps.length > 1 && (
                        <button type="button" className="danger" onClick={() => setDraftSteps(draftSteps.filter((_, i) => i !== idx))}>Remove</button>
                      )}
                    </div>
                  </div>
                ))}
                <div className="btn-row">
                  <button type="button" onClick={() => setDraftSteps([...draftSteps, { name: "Step", persona: "Coder", model: "", requires_human_approval: false }])}>+ Add Step</button>
                  <button type="button" onClick={() => setDraftSteps(DEFAULT_PIPELINE_STEPS)}>Reset Defaults</button>
                  <button className="primary" type="submit">Launch Pipeline</button>
                </div>
              </div>
            </form>

            {pipelines.map((p) => (
              <div key={p.id} className="panel">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <h3 style={{ margin: 0 }}>{p.name} <span className="muted mono">{p.workspace}</span></h3>
                  <span className={badgeClass(p.state)}>{p.state}</span>
                </div>
                <div className="pipeline-steps">
                  {p.steps.map((s) => (
                    <span key={s.id} className={badgeClass(s.state)}>{s.step_index + 1}. {s.name} ({s.state})</span>
                  ))}
                </div>
                {p.error_text && <div className="error-banner">{p.error_text}</div>}
                <div className="btn-row">
                  {["RUNNING", "QUEUED"].includes(p.state) && <button onClick={() => pipelineAction(p.id, "pause")}>Pause</button>}
                  {p.state === "PAUSED" && <button className="primary" onClick={() => pipelineAction(p.id, "resume")}>Resume</button>}
                  {p.state === "WAITING" && <button className="primary" onClick={() => pipelineAction(p.id, "approve")}>Approve Gate</button>}
                  {p.state === "FAILED" && <button className="primary" onClick={() => pipelineAction(p.id, "retry")}>Retry Failed Step</button>}
                  {["QUEUED", "RUNNING", "PAUSED", "WAITING"].includes(p.state) && <button className="danger" onClick={() => pipelineAction(p.id, "cancel")}>Cancel</button>}
                </div>
              </div>
            ))}

            <div className="panel">
              <h2>Handoff Feed</h2>
              {handoffs.map((h) => (
                <div key={h.id} className="stat-card" style={{ marginBottom: "0.6rem" }}>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <strong>{h.author} <span className="muted mono">{h.workspace}</span></strong>
                    <span className={badgeClass(h.pass_fail)}>{h.pass_fail}</span>
                  </div>
                  <p style={{ margin: "0.4rem 0", fontSize: "0.85rem" }}>{h.handoff_report}</p>
                  {h.recommended_next_action && <div className="muted">Next: {h.recommended_next_action}</div>}
                </div>
              ))}
            </div>
          </>
        )}

        {tab === "schedules" && (
          <>
            {isAdmin && (
              <form className="panel" onSubmit={saveSchedule}>
                <h2>Create Schedule (Cron / Interval)</h2>
                <div className="form-grid">
                  <div className="field"><label>Schedule Name</label><input required value={schedName} onChange={(e) => setSchedName(e.target.value)} placeholder="Nightly Maintenance" /></div>
                  <div className="field">
                    <label>Expression Type</label>
                    <select value={schedType} onChange={(e) => setSchedType(e.target.value)}>
                      <option value="interval">Interval (seconds)</option>
                      <option value="cron">Cron (e.g. 0 3 * * *)</option>
                    </select>
                  </div>
                  <div className="field"><label>Expression</label><input required value={schedExpr} onChange={(e) => setSchedExpr(e.target.value)} /></div>
                  <div className="field">
                    <label>Workspace</label>
                    <select value={schedWorkspace} onChange={(e) => setSchedWorkspace(e.target.value)}>
                      <option value="[Home]">[Home]</option>
                      <option value="[Work]">[Work]</option>
                    </select>
                  </div>
                  <div className="field"><label>Priority</label><input type="number" value={schedPriority} onChange={(e) => setSchedPriority(Number(e.target.value))} /></div>
                </div>
                <div className="btn-row">
                  <label className="checkbox-row"><input type="checkbox" checked={schedModes.includes("DAILY_SCHEDULE")} onChange={() => toggleScope(schedModes, "DAILY_SCHEDULE", setSchedModes)} /> DAILY_SCHEDULE</label>
                  <label className="checkbox-row"><input type="checkbox" checked={schedModes.includes("PROJECT_MODE")} onChange={() => toggleScope(schedModes, "PROJECT_MODE", setSchedModes)} /> PROJECT_MODE</label>
                </div>
                <div className="btn-row"><button className="primary" type="submit">Create Schedule</button></div>
              </form>
            )}

            <div className="panel">
              <h2>Configured Schedules</h2>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Name</th><th>Schedule</th><th>Modes</th><th>Next Run</th><th>Enabled</th><th>Actions</th></tr></thead>
                  <tbody>
                    {schedules.map((s) => (
                      <tr key={s.id}>
                        <td>{s.name}</td>
                        <td className="mono">{s.expression_type}: {s.expression}</td>
                        <td className="mono muted">{s.allowed_modes.join(", ")}</td>
                        <td className="mono muted">{s.next_run_at || "-"}</td>
                        <td><span className={badgeClass(s.enabled ? "pass" : "disabled")}>{s.enabled ? "ON" : "OFF"}</span></td>
                        <td>
                          <div className="btn-row" style={{ marginTop: 0 }}>
                            <button onClick={() => triggerSchedule(s.id)}>Trigger</button>
                            {isAdmin && <button onClick={() => toggleSchedule(s)}>{s.enabled ? "Disable" : "Enable"}</button>}
                            {isAdmin && <button className="danger" onClick={() => deleteSchedule(s.id)}>Delete</button>}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}

        {tab === "personas" && (
          <>
            {isAdmin && (
              <form className="panel" onSubmit={savePersona}>
                <h2>{personaId ? `Edit Persona (${personaId})` : "Create / Update Agent Persona"}</h2>
                <div className="form-grid">
                  <div className="field"><label>Name</label><input required value={personaName} onChange={(e) => setPersonaName(e.target.value)} placeholder="SecurityAuditor" /></div>
                  <div className="field"><label>Role</label><input value={personaRole} onChange={(e) => setPersonaRole(e.target.value)} placeholder="Security Review" /></div>
                  <div className="field"><label>Default Model (optional)</label><input value={personaModel} onChange={(e) => setPersonaModel(e.target.value)} placeholder="auto" /></div>
                  <div className="field"><label>Timeout (seconds)</label><input type="number" min={10} value={personaTimeout} onChange={(e) => setPersonaTimeout(Number(e.target.value))} /></div>
                </div>
                <div className="field" style={{ marginTop: "0.6rem" }}>
                  <label>System Prompt</label>
                  <textarea rows={3} required value={personaPrompt} onChange={(e) => setPersonaPrompt(e.target.value)} />
                </div>
                <div className="btn-row">
                  <button className="primary" type="submit">Save Persona</button>
                  {personaId && <button type="button" onClick={() => { setPersonaId(""); setPersonaName(""); setPersonaRole(""); setPersonaModel(""); setPersonaPrompt(""); }}>Cancel Edit</button>}
                </div>
              </form>
            )}

            <div className="grid-cards">
              {personas.map((p) => (
                <div key={p.id} className="panel">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <h3 style={{ margin: 0 }}>{p.name}</h3>
                    <span className="badge badge-info">{p.read_only ? "READ-ONLY" : "CUSTOM"}</span>
                  </div>
                  <div className="muted mono" style={{ marginTop: "0.25rem" }}>{p.role} · timeout {p.timeout_seconds}s {p.default_model ? `· model ${p.default_model}` : ""}</div>
                  <p style={{ fontSize: "0.84rem" }}>{p.system_prompt}</p>
                  {isAdmin && <div className="btn-row"><button onClick={() => editPersona(p)}>Edit</button></div>}
                </div>
              ))}
            </div>
          </>
        )}

        {tab === "logs" && (
          <div className="panel">
            <h2>Live SSE Event Stream</h2>
            <div className="log-feed">
              {events.slice().reverse().map((ev) => (
                <div key={ev.id} className="log-entry">
                  <span className="muted">#{ev.id} {ev.created_at}</span>{" "}
                  <strong style={{ color: "var(--cyan)" }}>{ev.event_type}</strong>{" "}
                  <span>{JSON.stringify(ev.payload)}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === "settings" && (
          <>
            {issuedSecret && <div className="success-banner mono">{issuedSecret}</div>}

            {isAdmin && (
              <div className="panel">
                <h2>Provider Credentials (Encrypted at Rest)</h2>
                <form onSubmit={saveProviderCred} style={{ marginBottom: "0.75rem" }}>
                  <div className="form-grid">
                    <div className="field"><label>Reference Name</label><input required value={provRef} onChange={(e) => setProvRef(e.target.value)} placeholder="anthropic-prod" /></div>
                    <div className="field"><label>Secret Value (encrypted, never shown again)</label><input required type="password" value={provSecret} onChange={(e) => setProvSecret(e.target.value)} placeholder="sk-..." /></div>
                    <div className="field"><label>Description</label><input value={provDesc} onChange={(e) => setProvDesc(e.target.value)} placeholder="Optional note" /></div>
                  </div>
                  <div className="btn-row"><button className="primary" type="submit">Store Encrypted Credential</button></div>
                </form>
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>Ref</th><th>Preview</th><th>Description</th><th>Action</th></tr></thead>
                    <tbody>
                      {providerCreds.map((c) => (
                        <tr key={c.ref}>
                          <td className="mono">{c.ref}</td>
                          <td className="mono muted">{c.masked_preview}</td>
                          <td>{c.description || "-"}</td>
                          <td><button className="danger" onClick={() => deleteProviderCred(c.ref)}>Delete</button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            <div className="grid-cards">
              <div className="panel">
                <h3>API Keys (Machine Clients)</h3>
                <div className="field"><label>Name</label><input value={newKeyName} onChange={(e) => setNewKeyName(e.target.value)} /></div>
                <div className="btn-row" style={{ marginBottom: "0.5rem" }}>
                  {ALL_SCOPES.map((sc) => (
                    <label key={sc} className="checkbox-row" style={{ paddingTop: 0 }}>
                      <input type="checkbox" checked={newKeyScopes.includes(sc)} onChange={() => toggleScope(newKeyScopes, sc, setNewKeyScopes)} /> {sc}
                    </label>
                  ))}
                  <button className="primary" onClick={() => issueCredential("api")}>Create API Key</button>
                </div>
                {apiKeys.map((k) => (
                  <div key={k.id} className="stat-card" style={{ marginBottom: "0.4rem" }}>
                    <div className="mono">{k.name} — {k.key_prefix}... [{k.scopes.join(",")}] {k.revoked ? "(REVOKED)" : ""}</div>
                    {!k.revoked && (
                      <div className="btn-row">
                        <button onClick={() => rotateCredential("api", k.id)}>Rotate</button>
                        <button className="danger" onClick={() => revokeCredential("api", k.id)}>Revoke</button>
                      </div>
                    )}
                  </div>
                ))}
              </div>

              <div className="panel">
                <h3>MCP Credentials (Agents / Automation)</h3>
                <div className="field"><label>Name</label><input value={newMcpName} onChange={(e) => setNewMcpName(e.target.value)} /></div>
                <div className="btn-row" style={{ marginBottom: "0.5rem" }}>
                  {ALL_SCOPES.map((sc) => (
                    <label key={sc} className="checkbox-row" style={{ paddingTop: 0 }}>
                      <input type="checkbox" checked={newMcpScopes.includes(sc)} onChange={() => toggleScope(newMcpScopes, sc, setNewMcpScopes)} /> {sc}
                    </label>
                  ))}
                  <button className="primary" onClick={() => issueCredential("mcp")}>Create MCP Credential</button>
                </div>
                {mcpCreds.map((k) => (
                  <div key={k.id} className="stat-card" style={{ marginBottom: "0.4rem" }}>
                    <div className="mono">{k.name} — {k.key_prefix}... [{k.scopes.join(",")}] {k.revoked ? "(REVOKED)" : ""}</div>
                    {!k.revoked && (
                      <div className="btn-row">
                        <button onClick={() => rotateCredential("mcp", k.id)}>Rotate</button>
                        <button className="danger" onClick={() => revokeCredential("mcp", k.id)}>Revoke</button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>

            {isAdmin && (
              <>
                <div className="panel">
                  <h2>Backup & Restore Status</h2>
                  <p className="muted mono">Backup dir: {backupDir || "./backups"}</p>
                  <div className="btn-row" style={{ marginBottom: "0.65rem" }}>
                    <button className="primary" onClick={createBackupNow}>Create Backup Now</button>
                    <button onClick={exportConfig}>Export Config (No Secrets)</button>
                  </div>
                  <div className="table-wrap">
                    <table>
                      <thead><tr><th>File</th><th>Schema</th><th>Size (bytes)</th><th>SHA-256</th><th>Created</th></tr></thead>
                      <tbody>
                        {backups.map((b) => (
                          <tr key={b.filename}>
                            <td className="mono">{b.filename}</td>
                            <td className="mono">{b.schema_version || "-"}</td>
                            <td className="mono">{b.size_bytes}</td>
                            <td className="mono muted">{b.checksum_sha256.slice(0, 16)}...</td>
                            <td className="mono muted">{b.created_at}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                <div className="panel">
                  <h2>Declarative Config Import (YAML / JSON)</h2>
                  <p className="muted">Idempotently import <span className="mono">resources.yaml</span>, <span className="mono">pipelines.yaml</span>, or a secret-free JSON export. Plaintext secrets are rejected; use <span className="mono">auth_ref</span> references.</p>
                  <div className="field" style={{ marginBottom: "0.6rem" }}>
                    <label>Upload YAML/JSON File (optional)</label>
                    <input type="file" accept=".yaml,.yml,.json" onChange={handleImportFile} />
                  </div>
                  <div className="field">
                    <label>YAML or JSON Content</label>
                    <textarea
                      rows={6}
                      className="mono"
                      value={importText}
                      onChange={(e) => setImportText(e.target.value)}
                      placeholder={"resources:\n  - id: node-1\n    display_name: LocalAI\n    provider_type: localai\n    base_url: http://localai:8080"}
                    />
                  </div>
                  <div className="btn-row">
                    <label className="checkbox-row" style={{ paddingTop: 0 }}>
                      <input type="checkbox" checked={importDryRun} onChange={(e) => setImportDryRun(e.target.checked)} /> Dry Run (validate only)
                    </label>
                    <button className="primary" disabled={!importText.trim()} onClick={runConfigImport}>
                      {importDryRun ? "Validate Config" : "Import Config"}
                    </button>
                  </div>
                  {importResult && (
                    <pre className="log-feed" style={{ marginTop: "0.65rem" }}>{JSON.stringify(importResult, null, 2)}</pre>
                  )}
                </div>
              </>
            )}

            <div className="panel">
              <h2>Audit Log</h2>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Status</th></tr></thead>
                  <tbody>
                    {audit.map((a) => (
                      <tr key={a.id}>
                        <td className="mono muted">{a.created_at}</td>
                        <td className="mono">{a.actor} ({a.actor_type})</td>
                        <td className="mono">{a.action}</td>
                        <td className="mono muted">{a.target_type}:{a.target_id}</td>
                        <td><span className={badgeClass(a.status === "success" ? "pass" : "fail")}>{a.status}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}

        {tab === "network" && (
          <div className="panel">
            <h2>Network Verification (Read-Only)</h2>
            <p className="muted">Advisory checks only. The orchestrator never modifies DNS, Caddy, VPN, Cloudflare, Unbound, OPNsense, or Omada automatically.</p>
            <div className="form-grid">
              <div className="field">
                <label>Hostname to verify</label>
                <input value={netHost} onChange={(e) => setNetHost(e.target.value)} />
              </div>
            </div>
            <div className="btn-row">
              <button className="primary" onClick={runNetworkVerify}>Run Read-Only DNS Check</button>
            </div>
            {netResult && (
              <pre className="log-feed" style={{ marginTop: "0.75rem" }}>{JSON.stringify(netResult, null, 2)}</pre>
            )}
          </div>
        )}
        </>
        )}
      </main>
    </div>
  );
};
