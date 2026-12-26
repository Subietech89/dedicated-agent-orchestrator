import React, { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch } from "./api";
import { AddResourceWizard } from "./components/AddResourceWizard";
import type {
  AuditRecord,
  ContinuitySummary,
  CredentialItem,
  EventItem,
  HandoffRecord,
  JobRecord,
  ModeStatus,
  ModelRecord,
  PipelineRecord,
  ResourceRecord
} from "./types";

type TabId = "overview" | "resources" | "models" | "jobs" | "pipelines" | "logs" | "settings" | "network";

const badgeClass = (state: string) => `badge badge-${state.toLowerCase()}`;

export const App: React.FC = () => {
  const [authChecked, setAuthChecked] = useState(false);
  const [user, setUser] = useState<{ id: string; name: string; scopes: string[] } | null>(null);
  const [loginUser, setLoginUser] = useState("admin");
  const [loginPass, setLoginPass] = useState("");
  const [loginErr, setLoginErr] = useState<string | null>(null);

  const [tab, setTab] = useState<TabId>("overview");
  const [workspaceFilter, setWorkspaceFilter] = useState<string>("");
  const [bannerErr, setBannerErr] = useState<string | null>(null);
  const [bannerOk, setBannerOk] = useState<string | null>(null);
  const [sseStatus, setSseStatus] = useState<"connected" | "reconnecting" | "polling">("reconnecting");

  const [mode, setMode] = useState<ModeStatus | null>(null);
  const [resources, setResources] = useState<ResourceRecord[]>([]);
  const [models, setModels] = useState<ModelRecord[]>([]);
  const [availableModels, setAvailableModels] = useState<Array<{ id: string; owned_by: string; resources: string[] }>>([]);
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [queueSummary, setQueueSummary] = useState<Record<string, number>>({});
  const [pipelines, setPipelines] = useState<PipelineRecord[]>([]);
  const [summaries, setSummaries] = useState<ContinuitySummary[]>([]);
  const [handoffs, setHandoffs] = useState<HandoffRecord[]>([]);
  const [audit, setAudit] = useState<AuditRecord[]>([]);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [apiKeys, setApiKeys] = useState<CredentialItem[]>([]);
  const [mcpCreds, setMcpCreds] = useState<CredentialItem[]>([]);
  const [issuedSecret, setIssuedSecret] = useState<string | null>(null);

  const [showWizard, setShowWizard] = useState(false);
  const [newPipeName, setNewPipeName] = useState("");
  const [newPipeBrief, setNewPipeBrief] = useState("");
  const [newPipeWorkspace, setNewPipeWorkspace] = useState("[Home]");
  const [newKeyName, setNewKeyName] = useState("cli-client");
  const [newMcpName, setNewMcpName] = useState("agy-mcp");
  const [netHost, setNetHost] = useState("orchestrator.swaneynet.com");
  const [netResult, setNetResult] = useState<Record<string, unknown> | null>(null);

  const lastEventIdRef = useRef<number>(0);

  const refreshAll = useCallback(async () => {
    try {
      const wsQuery = workspaceFilter ? `?workspace=${encodeURIComponent(workspaceFilter)}` : "";
      const [modeRes, resRes, modRes, jobRes, pipRes, contRes, audRes, evtRes] = await Promise.all([
        apiFetch<ModeStatus>("/api/mode"),
        apiFetch<{ items: ResourceRecord[] }>("/api/resources"),
        apiFetch<{ items: ModelRecord[]; available: Array<{ id: string; owned_by: string; resources: string[] }> }>("/api/models"),
        apiFetch<{ items: JobRecord[]; queue: Record<string, number> }>("/api/jobs"),
        apiFetch<{ items: PipelineRecord[] }>(`/api/pipelines${wsQuery}`),
        apiFetch<{ summaries: ContinuitySummary[]; recent_handoffs: HandoffRecord[] }>(`/api/continuity${wsQuery}`),
        apiFetch<{ items: AuditRecord[] }>("/api/audit?limit=60"),
        apiFetch<{ items: EventItem[] }>("/api/events/history?limit=80")
      ]);
      setMode(modeRes);
      setResources(resRes.items);
      setModels(modRes.items);
      setAvailableModels(modRes.available);
      setJobs(jobRes.items);
      setQueueSummary(jobRes.queue);
      setPipelines(pipRes.items);
      setSummaries(contRes.summaries);
      setHandoffs(contRes.recent_handoffs);
      setAudit(audRes.items);
      setEvents(evtRes.items);
      if (evtRes.items.length > 0) {
        lastEventIdRef.current = Math.max(lastEventIdRef.current, evtRes.items[evtRes.items.length - 1].id);
      }
      if (user?.scopes.includes("admin")) {
        const [k, m] = await Promise.all([
          apiFetch<{ items: CredentialItem[] }>("/api/auth/api-keys"),
          apiFetch<{ items: CredentialItem[] }>("/api/auth/mcp-credentials")
        ]);
        setApiKeys(k.items);
        setMcpCreds(m.items);
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setUser(null);
      }
    }
  }, [workspaceFilter, user]);

  useEffect(() => {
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

  // SSE stream with Last-Event-ID reconnect + polling fallback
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
          if (parsed.event_type.startsWith("mode.") || parsed.event_type.startsWith("resource.") || parsed.event_type.startsWith("pipeline.")) {
            refreshAll();
          }
        } catch {
          // ignore non-json
        }
      };
      ["mode.changed", "resource.created", "resource.updated", "resource.validated", "resource.activated",
       "resource.paused", "resource.resumed", "resource.health_changed", "gateway.routed",
       "job.created", "job.succeeded", "job.failed", "pipeline.created", "pipeline.step_completed",
       "pipeline.succeeded", "pipeline.failed", "pipeline.paused", "handoff.posted"].forEach((t) =>
        source?.addEventListener(t, handleMsg)
      );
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

  const submitPipeline = async (e: React.FormEvent) => {
    e.preventDefault();
    setBannerErr(null);
    try {
      await apiFetch("/api/pipelines", {
        method: "POST",
        body: JSON.stringify({ name: newPipeName, brief: newPipeBrief, workspace: newPipeWorkspace })
      });
      setNewPipeName("");
      setNewPipeBrief("");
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

  const issueCredential = async (type: "api" | "mcp") => {
    setIssuedSecret(null);
    try {
      const path = type === "api" ? "/api/auth/api-keys" : "/api/auth/mcp-credentials";
      const name = type === "api" ? newKeyName : newMcpName;
      const res = await apiFetch<{ secret: string; key_prefix: string }>(path, {
        method: "POST",
        body: JSON.stringify({ name })
      });
      setIssuedSecret(`${type.toUpperCase()} secret (shown ONCE): ${res.secret}`);
      await refreshAll();
    } catch (err) {
      setBannerErr(err instanceof Error ? err.message : "Credential creation failed");
    }
  };

  const revokeCredential = async (type: "api" | "mcp", id: string) => {
    const path = type === "api" ? `/api/auth/api-keys/${id}/revoke` : `/api/auth/mcp-credentials/${id}/revoke`;
    await apiFetch(path, { method: "POST" });
    await refreshAll();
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
              <div className="brand-sub">orchestrator.swaneynet.com</div>
            </div>
          </div>
          {loginErr && <div className="error-banner">{loginErr}</div>}
          <div className="field" style={{ marginBottom: "0.7rem" }}>
            <label>Username</label>
            <input value={loginUser} onChange={(e) => setLoginUser(e.target.value)} autoComplete="username" />
          </div>
          <div className="field" style={{ marginBottom: "0.9rem" }}>
            <label>Password</label>
            <input type="password" value={loginPass} onChange={(e) => setLoginPass(e.target.value)} autoComplete="current-password" />
          </div>
          <button className="primary" style={{ width: "100%" }} type="submit">Authenticate</button>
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
          <button
            className={mode?.current_mode === "PROJECT_MODE" ? "mode-project" : "mode-daily"}
            onClick={toggleMode}
          >
            {mode?.current_mode || "LOADING"}
          </button>
          <select style={{ width: "auto" }} value={workspaceFilter} onChange={(e) => setWorkspaceFilter(e.target.value)}>
            <option value="">All Workspaces</option>
            <option value="[Home]">[Home]</option>
            <option value="[Work]">[Work]</option>
          </select>
          <button onClick={refreshAll}>Refresh</button>
          <button onClick={handleLogout}>Logout</button>
        </div>
      </header>

      <nav className="nav-tabs">
        {([
          ["overview", "Where We Left Off"],
          ["resources", "Resources"],
          ["models", "Models"],
          ["jobs", "Jobs & Queue"],
          ["pipelines", "Pipelines & Handoffs"],
          ["logs", "Live Logs"],
          ["settings", "Auth & Audit"],
          ["network", "Network Verify"]
        ] as Array<[TabId, string]>).map(([id, label]) => (
          <button key={id} className={`nav-tab ${tab === id ? "active" : ""}`} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </nav>

      <main className="main-content">
        {bannerErr && <div className="error-banner">{bannerErr}</div>}
        {bannerOk && <div className="success-banner">{bannerOk}</div>}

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
                    <button className="danger" onClick={() => resourceAction(r.id, "disable")}>Disable</button>
                  </div>
                </div>
              ))}
            </div>
          </>
        )}

        {tab === "models" && (
          <div className="panel">
            <h2>Model Availability & Discovered Models</h2>
            <p className="muted">OpenAI endpoint <span className="mono">GET /v1/models</span> exposes only models on healthy, enabled, unpaused nodes.</p>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Model</th><th>Resource</th><th>State</th><th>Enabled</th></tr></thead>
                <tbody>
                  {models.map((m) => (
                    <tr key={m.id}>
                      <td className="mono">{m.provider_model_name}</td>
                      <td>{m.resource_name || m.resource_id}</td>
                      <td><span className={badgeClass(m.resource_state || "UNKNOWN")}>{m.resource_state}</span></td>
                      <td>{m.enabled ? "YES" : "NO"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === "jobs" && (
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
        )}

        {tab === "pipelines" && (
          <>
            <form className="panel" onSubmit={submitPipeline}>
              <h2>Launch Sequential Pipeline (Architect → Coder → Reviewer → Tester)</h2>
              <div className="form-grid">
                <div className="field"><label>Pipeline Name</label><input required value={newPipeName} onChange={(e) => setNewPipeName(e.target.value)} placeholder="Feature X Build" /></div>
                <div className="field">
                  <label>Workspace</label>
                  <select value={newPipeWorkspace} onChange={(e) => setNewPipeWorkspace(e.target.value)}>
                    <option value="[Home]">[Home]</option>
                    <option value="[Work]">[Work]</option>
                  </select>
                </div>
              </div>
              <div className="field" style={{ marginTop: "0.6rem" }}>
                <label>Project Brief</label>
                <textarea rows={2} value={newPipeBrief} onChange={(e) => setNewPipeBrief(e.target.value)} placeholder="Describe goals, acceptance criteria, and constraints..." />
              </div>
              <div className="btn-row"><button className="primary" type="submit">Launch Pipeline</button></div>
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
            <div className="grid-cards">
              <div className="panel">
                <h3>API Keys (Machine Clients)</h3>
                <div className="btn-row" style={{ marginBottom: "0.6rem" }}>
                  <input value={newKeyName} onChange={(e) => setNewKeyName(e.target.value)} placeholder="key name" />
                  <button className="primary" onClick={() => issueCredential("api")}>Create API Key</button>
                </div>
                {apiKeys.map((k) => (
                  <div key={k.id} className="stat-card" style={{ marginBottom: "0.4rem" }}>
                    <div className="mono">{k.name} — {k.key_prefix}... {k.revoked ? "(REVOKED)" : ""}</div>
                    {!k.revoked && <button className="danger" onClick={() => revokeCredential("api", k.id)}>Revoke</button>}
                  </div>
                ))}
              </div>

              <div className="panel">
                <h3>MCP Credentials (agy / Automation)</h3>
                <div className="btn-row" style={{ marginBottom: "0.6rem" }}>
                  <input value={newMcpName} onChange={(e) => setNewMcpName(e.target.value)} placeholder="credential name" />
                  <button className="primary" onClick={() => issueCredential("mcp")}>Create MCP Credential</button>
                </div>
                {mcpCreds.map((k) => (
                  <div key={k.id} className="stat-card" style={{ marginBottom: "0.4rem" }}>
                    <div className="mono">{k.name} — {k.key_prefix}... {k.revoked ? "(REVOKED)" : ""}</div>
                    {!k.revoked && <button className="danger" onClick={() => revokeCredential("mcp", k.id)}>Revoke</button>}
                  </div>
                ))}
              </div>
            </div>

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
            <p className="muted">Advisory checks only. The orchestrator never modifies Tailscale, Cloudflare, DNS, Caddy, Unbound, OPNsense, or Omada.</p>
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
      </main>
    </div>
  );
};
