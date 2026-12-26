import React, { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../api";
import type {
  ActionProposal,
  BuildTemplateRecord,
  ChatMessageRecord,
  ChatThreadRecord,
  FailoverBriefing,
  KnowledgeEntry,
  PersonaRecord,
  ProjectArtifact,
  ProjectRecord
} from "../types";

interface Props {
  availableModels: Array<{ id: string }>;
  personas: PersonaRecord[];
  onRefreshParent: () => void;
}

const badgeClass = (state: string) => `badge badge-${state.toLowerCase()}`;

export const WorkspaceStudio: React.FC<Props> = ({ availableModels, personas, onRefreshParent }) => {
  const [projects, setProjects] = useState<ProjectRecord[]>([]);
  const [templates, setTemplates] = useState<BuildTemplateRecord[]>([]);
  const [briefing, setBriefing] = useState<FailoverBriefing | null>(null);
  const [knowledge, setKnowledge] = useState<KnowledgeEntry[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null);
  const [threads, setThreads] = useState<ChatThreadRecord[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessageRecord[]>([]);
  const [groupedFiles, setGroupedFiles] = useState<Record<string, ProjectArtifact[]>>({});
  const [proposals, setProposals] = useState<ActionProposal[]>([]);

  const [mobilePane, setMobilePane] = useState<"threads" | "chat" | "files">("chat");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  // New project modal
  const [showNewProject, setShowNewProject] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [newCategory, setNewCategory] = useState("coding");
  const [newTemplate, setNewTemplate] = useState("python-fastapi");
  const [newModel, setNewModel] = useState("");

  // Chat composer
  const [prompt, setPrompt] = useState("");
  const [chatMode, setChatMode] = useState<"agent" | "chat" | "image" | "video">("agent");
  const [selectedPersona, setSelectedPersona] = useState("Builder");
  const [selectedModel, setSelectedModel] = useState("");
  const [showWhereLeftOff, setShowWhereLeftOff] = useState(true);

  // Artifact preview/editor modal
  const [previewArt, setPreviewArt] = useState<ProjectArtifact | null>(null);
  const [previewContent, setPreviewContent] = useState("");
  const [previewIsBinary, setPreviewIsBinary] = useState(false);

  // Quick knowledge note
  const [kTitle, setKTitle] = useState("");
  const [kCategory, setKCategory] = useState("runbook");
  const [kContent, setKContent] = useState("");
  const [showTemplatePicker, setShowTemplatePicker] = useState(false);

  const activeProject = projects.find((p) => p.id === selectedProjectId) || null;

  const loadLauncher = useCallback(async () => {
    try {
      const [pRes, tRes, bRes, kRes] = await Promise.all([
        apiFetch<{ items: ProjectRecord[] }>("/api/projects"),
        apiFetch<{ items: BuildTemplateRecord[] }>("/api/templates"),
        apiFetch<FailoverBriefing>("/api/failover/briefing"),
        apiFetch<{ items: KnowledgeEntry[] }>("/api/knowledge")
      ]);
      setProjects(pRes.items);
      setTemplates(tRes.items);
      setBriefing(bRes);
      setKnowledge(kRes.items);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load workspaces");
    }
  }, []);

  const loadProject = useCallback(async (pid: string) => {
    try {
      const [thrRes, filesRes, prpRes] = await Promise.all([
        apiFetch<{ items: ChatThreadRecord[] }>(`/api/projects/${pid}/threads`),
        apiFetch<{ grouped: Record<string, ProjectArtifact[]> }>(`/api/projects/${pid}/files`),
        apiFetch<{ items: ActionProposal[] }>(`/api/ops/proposals?project_id=${encodeURIComponent(pid)}`)
      ]);
      setThreads(thrRes.items);
      setGroupedFiles(filesRes.grouped);
      setProposals(prpRes.items);
      if (thrRes.items.length > 0) {
        const tid = thrRes.items[0].id;
        setActiveThreadId((prev) => (prev && thrRes.items.some((t) => t.id === prev) ? prev : tid));
      } else {
        setActiveThreadId(null);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load project");
    }
  }, []);

  const loadMessages = useCallback(async (pid: string, tid: string) => {
    try {
      const res = await apiFetch<{ items: ChatMessageRecord[] }>(`/api/projects/${pid}/threads/${tid}/messages`);
      setMessages(res.items);
    } catch {
      setMessages([]);
    }
  }, []);

  useEffect(() => {
    loadLauncher();
  }, [loadLauncher]);

  useEffect(() => {
    if (selectedProjectId) {
      loadProject(selectedProjectId);
    }
  }, [selectedProjectId, loadProject]);

  useEffect(() => {
    if (selectedProjectId && activeThreadId) {
      loadMessages(selectedProjectId, activeThreadId);
    }
  }, [selectedProjectId, activeThreadId, loadMessages]);

  const createProject = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const proj = await apiFetch<ProjectRecord>("/api/projects", {
        method: "POST",
        body: JSON.stringify({
          name: newName,
          description: newDesc,
          category: newCategory,
          template: newTemplate || null,
          default_model: newModel || null,
          persona: newCategory === "ops" ? "Docker Manager" : "Builder"
        })
      });
      setShowNewProject(false);
      setNewName("");
      setNewDesc("");
      await loadLauncher();
      setSelectedProjectId(proj.id);
      setNotice(`Project '${proj.name}' created${newTemplate ? ` with ${newTemplate} blueprint` : ""}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Project creation failed");
    }
  };

  const openOpsWorkspace = async () => {
    const existing = projects.find((p) => p.category === "ops");
    if (existing) {
      setSelectedProjectId(existing.id);
      setSelectedPersona("Docker Manager");
      return;
    }
    try {
      const proj = await apiFetch<ProjectRecord>("/api/projects", {
        method: "POST",
        body: JSON.stringify({
          name: "Homelab Ops & Docker",
          description: "Failover diagnostics, container health, and runbooks.",
          category: "ops",
          persona: "Docker Manager"
        })
      });
      await loadLauncher();
      setSelectedProjectId(proj.id);
      setSelectedPersona("Docker Manager");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to open Ops workspace");
    }
  };

  const createThread = async () => {
    if (!selectedProjectId) return;
    const thr = await apiFetch<ChatThreadRecord>(`/api/projects/${selectedProjectId}/threads`, {
      method: "POST",
      body: JSON.stringify({ title: `${selectedPersona} Session`, persona: selectedPersona, model: selectedModel || null })
    });
    setThreads((prev) => [thr, ...prev]);
    setActiveThreadId(thr.id);
  };

  const applyTemplateToActive = async (slug: string) => {
    if (!selectedProjectId) return;
    setError(null);
    try {
      const res = await apiFetch<{ created_files: string[] }>(`/api/projects/${selectedProjectId}/apply-template`, {
        method: "POST",
        body: JSON.stringify({ template: slug })
      });
      setShowTemplatePicker(false);
      setNotice(`Applied '${slug}' (${res.created_files.length} files added).`);
      await loadProject(selectedProjectId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to apply template");
    }
  };

  const sendMessage = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedProjectId || !activeThreadId || !prompt.trim() || sending) return;
    setSending(true);
    setError(null);
    const text = prompt.trim();
    setPrompt("");
    try {
      const resp = await fetch(`/api/projects/${selectedProjectId}/threads/${activeThreadId}/chat`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          mode: chatMode,
          model: selectedModel || null,
          persona: selectedPersona
        })
      });
      if (!resp.ok || !resp.body) {
        throw new Error(`Chat failed (HTTP ${resp.status})`);
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const chunk of parts) {
          const evMatch = chunk.match(/^event:\s*(.+)$/m);
          const dataMatch = chunk.match(/^data:\s*(.+)$/m);
          if (!evMatch || !dataMatch) continue;
          const evType = evMatch[1].trim();
          const data = JSON.parse(dataMatch[1]);
          if (evType === "error") {
            setError(String(data.message || "Agent error"));
          } else if (evType === "proposal") {
            setProposals((prev) => [data as ActionProposal, ...prev]);
          }
        }
      }
      await Promise.all([loadMessages(selectedProjectId, activeThreadId), loadProject(selectedProjectId), loadLauncher()]);
      onRefreshParent();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message");
    } finally {
      setSending(false);
    }
  };

  const uploadFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !selectedProjectId) return;
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch(`/api/projects/${selectedProjectId}/files/upload`, {
      method: "POST",
      credentials: "include",
      body: fd
    });
    if (!resp.ok) {
      setError(`Upload failed (HTTP ${resp.status})`);
    } else {
      setNotice(`Uploaded ${file.name}`);
      await loadProject(selectedProjectId);
    }
    e.target.value = "";
  };

  const openArtifact = async (art: ProjectArtifact) => {
    setPreviewArt(art);
    if (art.artifact_type === "image" || art.artifact_type === "video") {
      setPreviewIsBinary(true);
      setPreviewContent("");
      return;
    }
    try {
      const data = await apiFetch<{ content: string; is_binary: boolean }>(
        `/api/projects/${art.project_id}/files/content?path=${encodeURIComponent(art.relative_path)}`
      );
      setPreviewIsBinary(data.is_binary);
      setPreviewContent(data.content);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cannot preview file");
    }
  };

  const savePreviewEdit = async () => {
    if (!previewArt) return;
    await apiFetch(`/api/projects/${previewArt.project_id}/files/content`, {
      method: "PUT",
      body: JSON.stringify({ path: previewArt.relative_path, content: previewContent })
    });
    setNotice(`Saved ${previewArt.relative_path}`);
    await loadProject(previewArt.project_id);
  };

  const decideProposal = async (id: string, action: "approve" | "reject") => {
    await apiFetch(`/api/ops/proposals/${id}/${action}`, { method: "POST" });
    if (selectedProjectId) await loadProject(selectedProjectId);
    await loadLauncher();
  };

  const saveKnowledge = async (e: React.FormEvent) => {
    e.preventDefault();
    await apiFetch("/api/knowledge", {
      method: "POST",
      body: JSON.stringify({ category: kCategory, title: kTitle, content: kContent, project_id: selectedProjectId })
    });
    setKTitle("");
    setKContent("");
    setNotice("Saved to Brain Memory");
    await loadLauncher();
  };

  const personaNames = personas.length
    ? personas.map((p) => p.name)
    : ["Builder", "Docker Manager", "Homelab Ops", "Media Director"];

  // ── Project Launcher / Home ──
  if (!selectedProjectId) {
    return (
      <div>
        {error && <div className="error-banner">{error}</div>}
        {notice && <div className="success-banner">{notice}</div>}

        {briefing && (
          <div className="panel" style={{ borderColor: briefing.pending_proposals.length ? "var(--amber)" : "var(--cyan)" }}>
            <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
              <div>
                <h2 style={{ margin: 0 }}>Take Over / Failover Briefing</h2>
                <div className="muted mono" style={{ marginTop: "0.25rem" }}>
                  Last agy sync: {briefing.last_agy_sync ? `${briefing.last_agy_sync.actor} @ ${briefing.last_agy_sync.synced_at}` : "none yet"} ·
                  Unhealthy nodes: {briefing.unhealthy_resources.length} ·
                  Docker proxy: {briefing.docker_proxy.configured ? `${briefing.docker_proxy.containers_count} containers (${briefing.docker_proxy.unhealthy_containers.length} unhealthy)` : "not configured"} ·
                  Pending approvals: {briefing.pending_proposals.length}
                </div>
              </div>
              <div className="btn-row" style={{ marginTop: 0 }}>
                <button className="primary" onClick={openOpsWorkspace}>Open Docker Manager / Ops</button>
                <button onClick={() => setShowNewProject(true)}>+ New Project</button>
              </div>
            </div>
          </div>
        )}

        <div className="panel">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0 }}>Project Workspaces</h2>
            <button className="primary" onClick={() => setShowNewProject((v) => !v)}>+ New Project</button>
          </div>

          {projects.length === 0 ? (
            <p className="muted">No workspaces yet. Create your first coding, media, or homelab ops project to open the AI Chat Studio.</p>
          ) : (
            <div className="grid-cards">
              {projects.map((p) => (
                <div key={p.id} className="stat-card" style={{ cursor: "pointer" }} onClick={() => setSelectedProjectId(p.id)}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <strong>{p.name}</strong>
                    <span className="badge badge-queued">{p.category}</span>
                  </div>
                  <div className="muted mono" style={{ marginTop: "0.25rem" }}>
                    {p.file_count} files · {p.image_count} imgs · {p.video_count} vids · {p.thread_count} chats
                  </div>
                  <p style={{ fontSize: "0.82rem", margin: "0.45rem 0 0 0" }}>{p.continuity_summary}</p>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="panel">
          <h2>Brain Memory ({knowledge.length} entries)</h2>
          <form onSubmit={saveKnowledge} className="form-grid" style={{ marginBottom: "0.75rem" }}>
            <div className="field"><label>Category</label>
              <select value={kCategory} onChange={(e) => setKCategory(e.target.value)}>
                <option value="runbook">Runbook</option>
                <option value="topology">Topology</option>
                <option value="service_inventory">Service Inventory</option>
                <option value="incident">Incident</option>
                <option value="decision">Decision</option>
              </select>
            </div>
            <div className="field"><label>Title</label><input required value={kTitle} onChange={(e) => setKTitle(e.target.value)} placeholder="e.g. Caddy Reverse Proxy Map" /></div>
            <div className="field"><label>Content</label><input required value={kContent} onChange={(e) => setKContent(e.target.value)} placeholder="Key facts, ports, commands..." /></div>
            <div className="btn-row" style={{ alignItems: "end" }}><button className="primary" type="submit">Save Note</button></div>
          </form>
          <div className="grid-cards">
            {knowledge.slice(0, 6).map((n) => (
              <div key={n.id} className="stat-card">
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <strong>{n.title}</strong>
                  <span className="badge badge-info">{n.category}</span>
                </div>
                <p className="muted" style={{ margin: "0.35rem 0 0 0" }}>{n.content}</p>
              </div>
            ))}
          </div>
        </div>

        {showNewProject && (
          <div className="modal-backdrop">
            <form className="modal-card" onSubmit={createProject}>
              <h3>Create Project Workspace</h3>
              <div className="form-grid">
                <div className="field"><label>Project Name</label><input required value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="My App" /></div>
                <div className="field"><label>Category</label>
                  <select value={newCategory} onChange={(e) => setNewCategory(e.target.value)}>
                    <option value="coding">Coding</option>
                    <option value="media">Media / Creative</option>
                    <option value="ops">Homelab Ops</option>
                    <option value="research">Research</option>
                  </select>
                </div>
                <div className="field"><label>Build Structure / Template</label>
                  <select value={newTemplate} onChange={(e) => setNewTemplate(e.target.value)}>
                    <option value="">Empty workspace</option>
                    {templates.map((t) => (
                      <option key={t.id} value={t.slug}>{t.name} ({t.stack})</option>
                    ))}
                  </select>
                </div>
                <div className="field"><label>Default Model (optional)</label>
                  <select value={newModel} onChange={(e) => setNewModel(e.target.value)}>
                    <option value="">Auto (best available)</option>
                    {availableModels.map((m) => <option key={m.id} value={m.id}>{m.id}</option>)}
                  </select>
                </div>
              </div>
              <div className="field" style={{ marginTop: "0.6rem" }}>
                <label>Description / Brief</label>
                <textarea rows={2} value={newDesc} onChange={(e) => setNewDesc(e.target.value)} />
              </div>
              <div className="btn-row">
                <button className="primary" type="submit">Create & Open Workspace</button>
                <button type="button" onClick={() => setShowNewProject(false)}>Cancel</button>
              </div>
            </form>
          </div>
        )}
      </div>
    );
  }

  // ── 3-Pane Project Workspace View ──
  return (
    <div>
      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="success-banner">{notice}</div>}

      <div className="ws-mobile-tabs">
        <button className={mobilePane === "threads" ? "primary" : ""} onClick={() => setMobilePane("threads")}>Chats</button>
        <button className={mobilePane === "chat" ? "primary" : ""} onClick={() => setMobilePane("chat")}>AI Space</button>
        <button className={mobilePane === "files" ? "primary" : ""} onClick={() => setMobilePane("files")}>Files</button>
      </div>

      <div className="workspace-grid">
        {/* Left Rail */}
        <aside className={`ws-pane ${mobilePane !== "threads" ? "ws-hide-mobile" : ""}`}>
          <button onClick={() => setSelectedProjectId(null)} style={{ marginBottom: "0.6rem" }}>← All Projects</button>
          <strong style={{ color: "var(--cyan)" }}>{activeProject?.name}</strong>
          <div className="muted mono" style={{ marginBottom: "0.6rem" }}>{activeProject?.category}</div>
          <div className="btn-row" style={{ marginTop: 0, marginBottom: "0.6rem" }}>
            <button className="primary" onClick={createThread}>+ New Thread</button>
            <button onClick={() => setShowTemplatePicker((v) => !v)}>+ Template</button>
          </div>
          {showTemplatePicker && (
            <div className="stat-card" style={{ marginBottom: "0.6rem" }}>
              <div className="stat-label">Apply Build Blueprint</div>
              <div className="btn-row">
                {templates.map((t) => (
                  <button key={t.id} onClick={() => applyTemplateToActive(t.slug)}>{t.slug}</button>
                ))}
              </div>
            </div>
          )}
          <div style={{ display: "flex", flexDirection: "column", gap: "0.3rem", overflowY: "auto" }}>
            {threads.map((t) => (
              <button
                key={t.id}
                className={t.id === activeThreadId ? "mode-daily" : ""}
                style={{ textAlign: "left" }}
                onClick={() => { setActiveThreadId(t.id); setMobilePane("chat"); }}
              >
                <div>{t.title}</div>
                <div className="muted mono" style={{ fontSize: "0.7rem" }}>{t.persona}</div>
              </button>
            ))}
          </div>
        </aside>

        {/* Center Pane: AI Chat Space */}
        <section className={`ws-pane ${mobilePane !== "chat" ? "ws-hide-mobile" : ""}`}>
          {activeProject && (
            <div className="stat-card" style={{ marginBottom: "0.5rem" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }} onClick={() => setShowWhereLeftOff((v) => !v)}>
                <span className="stat-label">Where We Left Off</span>
                <span className="muted mono">{showWhereLeftOff ? "hide" : "show"}</span>
              </div>
              {showWhereLeftOff && <div style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>{activeProject.continuity_summary}</div>}
            </div>
          )}

          <div className="ws-chat-feed">
            {messages.map((m) => (
              <div key={m.id} className={`chat-msg ${m.role}`}>
                <div className="muted mono" style={{ fontSize: "0.7rem", marginBottom: "0.2rem" }}>
                  {m.role.toUpperCase()} {m.resource_id ? `· ${m.resource_id}` : ""} {m.model_used ? `· ${m.model_used}` : ""}
                </div>
                <div>{m.content}</div>
                {m.attachments.map((aid) => {
                  const allArts = Object.values(groupedFiles).flat();
                  const art = allArts.find((a) => a.id === aid);
                  if (!art) return null;
                  const url = `/api/projects/${art.project_id}/artifacts/${art.id}/download`;
                  if (art.artifact_type === "image") {
                    return <img key={aid} src={url} alt={art.relative_path} style={{ maxWidth: "280px", borderRadius: "8px", marginTop: "0.4rem", display: "block" }} />;
                  }
                  if (art.artifact_type === "video") {
                    return <video key={aid} src={url} controls style={{ maxWidth: "320px", borderRadius: "8px", marginTop: "0.4rem", display: "block" }} />;
                  }
                  return <div key={aid} className="muted mono" style={{ marginTop: "0.25rem" }}>📎 {art.relative_path}</div>;
                })}
              </div>
            ))}

            {proposals.filter((p) => p.status === "PENDING").map((pr) => (
              <div key={pr.id} className="proposal-card">
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <strong>Approval Required: {pr.action_type} → {pr.target}</strong>
                  <span className={badgeClass(pr.status)}>{pr.status}</span>
                </div>
                <p style={{ margin: "0.35rem 0", fontSize: "0.84rem" }}>{pr.impact_summary}</p>
                {pr.command_preview && <div className="mono muted">{pr.command_preview}</div>}
                {pr.rollback_note && <div className="muted" style={{ fontSize: "0.78rem" }}>Rollback: {pr.rollback_note}</div>}
                <div className="btn-row">
                  <button className="primary" onClick={() => decideProposal(pr.id, "approve")}>Approve</button>
                  <button className="danger" onClick={() => decideProposal(pr.id, "reject")}>Reject</button>
                </div>
              </div>
            ))}
          </div>

          <form onSubmit={sendMessage} style={{ borderTop: "1px solid var(--border)", paddingTop: "0.6rem", marginTop: "0.4rem" }}>
            <div className="form-grid" style={{ marginBottom: "0.45rem" }}>
              <select value={selectedPersona} onChange={(e) => setSelectedPersona(e.target.value)}>
                {personaNames.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
              <select value={chatMode} onChange={(e) => setChatMode(e.target.value as "agent" | "chat" | "image" | "video")}>
                <option value="agent">Build Agent (tools)</option>
                <option value="chat">Chat Only</option>
                <option value="image">Generate Image</option>
                <option value="video">Generate Video</option>
              </select>
              <select value={selectedModel} onChange={(e) => setSelectedModel(e.target.value)}>
                <option value="">Auto model</option>
                {availableModels.map((m) => <option key={m.id} value={m.id}>{m.id}</option>)}
              </select>
            </div>
            <div style={{ display: "flex", gap: "0.45rem" }}>
              <input
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder={chatMode === "image" || chatMode === "video" ? `Describe ${chatMode} to generate...` : "Ask Orchestrator to build, diagnose, or plan..."}
              />
              <button className="primary" type="submit" disabled={sending}>{sending ? "..." : "Send"}</button>
            </div>
          </form>
        </section>

        {/* Right Rail: Stacked Project Files */}
        <aside className={`ws-pane ${mobilePane !== "files" ? "ws-hide-mobile" : ""}`}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem" }}>
            <strong style={{ color: "var(--cyan)" }}>Project Files</strong>
            <label style={{ cursor: "pointer", fontSize: "0.75rem", color: "var(--cyan)" }}>
              + Upload
              <input type="file" onChange={uploadFile} style={{ display: "none" }} />
            </label>
          </div>
          <div style={{ overflowY: "auto", flex: 1 }}>
            {(["code", "doc", "handoff", "image", "video", "other"] as const).map((bucket) => {
              const list = groupedFiles[bucket] || [];
              if (!list.length) return null;
              return (
                <div key={bucket} style={{ marginBottom: "0.65rem" }}>
                  <div className="stat-label" style={{ marginBottom: "0.2rem" }}>{bucket} ({list.length})</div>
                  {list.map((art) => (
                    <div key={art.id} className="file-item" onClick={() => openArtifact(art)}>
                      <span>{art.relative_path}</span>
                      <span className="muted">{Math.max(1, Math.round(art.size_bytes / 1024))}k</span>
                    </div>
                  ))}
                </div>
              );
            })}
            {Object.values(groupedFiles).every((l) => !l.length) && (
              <p className="muted">No files yet. Apply a template, upload a file, or ask Builder to create one.</p>
            )}
          </div>
        </aside>
      </div>

      {/* Artifact Preview / Editor Modal */}
      {previewArt && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.6rem" }}>
              <strong className="mono">{previewArt.relative_path}</strong>
              <div className="btn-row" style={{ marginTop: 0 }}>
                <a href={`/api/projects/${previewArt.project_id}/artifacts/${previewArt.id}/download`} target="_blank" rel="noreferrer">Download</a>
                <button onClick={() => setPreviewArt(null)}>Close</button>
              </div>
            </div>
            {previewArt.artifact_type === "image" ? (
              <img src={`/api/projects/${previewArt.project_id}/artifacts/${previewArt.id}/download`} alt={previewArt.relative_path} style={{ maxWidth: "100%", borderRadius: "8px" }} />
            ) : previewArt.artifact_type === "video" ? (
              <video src={`/api/projects/${previewArt.project_id}/artifacts/${previewArt.id}/download`} controls style={{ maxWidth: "100%", borderRadius: "8px" }} />
            ) : previewIsBinary ? (
              <p className="muted">Binary file — use Download to open.</p>
            ) : (
              <>
                <textarea className="mono" rows={16} value={previewContent} onChange={(e) => setPreviewContent(e.target.value)} />
                <div className="btn-row">
                  <button className="primary" onClick={savePreviewEdit}>Save File</button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
