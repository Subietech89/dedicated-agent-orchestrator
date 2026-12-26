import React, { useState } from "react";
import { apiFetch } from "../api";
import type { ProviderCredentialItem, ResourceRecord, ValidationResult } from "../types";

interface Props {
  credentialRefs?: ProviderCredentialItem[];
  onClose: () => void;
  onComplete: () => void;
}

const STEPS = [
  "1. Provider",
  "2. Connection",
  "3. Scheduling",
  "4. Validate",
  "5. Capabilities",
  "6. Activate"
];

export const AddResourceWizard: React.FC<Props> = ({ credentialRefs = [], onClose, onComplete }) => {
  const [step, setStep] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [providerType, setProviderType] = useState("localai");
  const [displayName, setDisplayName] = useState("");
  const [baseUrl, setBaseUrl] = useState("http://localai:8080");
  const [healthUrl, setHealthUrl] = useState("");
  const [networkLocation, setNetworkLocation] = useState("local_docker");
  const [tlsVerify, setTlsVerify] = useState(true);
  const [authRef, setAuthRef] = useState("");
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");

  const [priority, setPriority] = useState(50);
  const [maxConcurrent, setMaxConcurrent] = useState(1);
  const [gpuSlotLimit, setGpuSlotLimit] = useState(1);
  const [declaredVram, setDeclaredVram] = useState("12");
  const [isGpu, setIsGpu] = useState(true);
  const [projectEligible, setProjectEligible] = useState(true);
  const [backgroundEligible, setBackgroundEligible] = useState(true);

  const [created, setCreated] = useState<ResourceRecord | null>(null);
  const [validation, setValidation] = useState<ValidationResult | null>(null);

  const createAndValidate = async () => {
    setError(null);
    setBusy(true);
    try {
      let res = created;
      if (!res) {
        res = await apiFetch<ResourceRecord>("/api/resources", {
          method: "POST",
          body: JSON.stringify({
            display_name: displayName || `${providerType}-node`,
            provider_type: providerType,
            base_url: baseUrl,
            health_url: healthUrl || null,
            network_location: networkLocation,
            tls_verify: tlsVerify,
            auth_ref: authRef || null,
            declared_vram_gb: declaredVram ? Number(declaredVram) : null,
            is_gpu: isGpu,
            priority,
            max_concurrent_requests: maxConcurrent,
            gpu_slot_limit: isGpu ? gpuSlotLimit : 0,
            project_eligible: projectEligible,
            background_eligible: backgroundEligible,
            description,
            tags: tags.split(",").map((t) => t.trim()).filter(Boolean)
          })
        });
        setCreated(res);
      }
      const val = await apiFetch<ValidationResult>(`/api/resources/${res.id}/validate`, {
        method: "POST"
      });
      setValidation(val);
      setStep(4);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Validation failed");
    } finally {
      setBusy(false);
    }
  };

  const activate = async () => {
    if (!created) return;
    setError(null);
    setBusy(true);
    try {
      await apiFetch(`/api/resources/${created.id}/activate`, { method: "POST" });
      onComplete();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Activation failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="panel">
      <h3>Add Remote Resource — 6-Step Workflow</h3>
      <div className="stepper">
        {STEPS.map((label, idx) => (
          <span key={label} className={`step-pill ${idx === step ? "active" : idx < step ? "done" : ""}`}>
            {label}
          </span>
        ))}
      </div>
      {error && <div className="error-banner">{error}</div>}

      {step === 0 && (
        <div className="field">
          <label>Select Provider Adapter</label>
          <select value={providerType} onChange={(e) => setProviderType(e.target.value)}>
            <option value="localai">LocalAI (local server / RX 7700 XT)</option>
            <option value="ollama">Ollama (LAN / Remote Private / Gaming PC)</option>
            <option value="lmstudio">LM Studio</option>
            <option value="openai_compatible">Generic OpenAI-compatible HTTP</option>
            <option value="comfyui">ComfyUI (Image & Video Workflows)</option>
            <option value="openai">OpenAI (cloud — opt-in required)</option>
            <option value="anthropic">Anthropic native Messages API (cloud — opt-in required)</option>
            <option value="gemini">Gemini (cloud — opt-in required)</option>
          </select>
          <div className="btn-row">
            <button className="primary" onClick={() => setStep(1)}>Next: Connection</button>
            <button onClick={onClose}>Cancel</button>
          </div>
        </div>
      )}

      {step === 1 && (
        <>
          <div className="form-grid">
            <div className="field">
              <label>Resource Name</label>
              <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="Node 1 LocalAI" />
            </div>
            <div className="field">
              <label>Base URL</label>
              <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="http://localai:8080" />
            </div>
            <div className="field">
              <label>Health URL (optional override)</label>
              <input value={healthUrl} onChange={(e) => setHealthUrl(e.target.value)} placeholder="/readyz" />
            </div>
            <div className="field">
              <label>Network Location</label>
              <select value={networkLocation} onChange={(e) => setNetworkLocation(e.target.value)}>
                <option value="local_docker">Local Docker</option>
                <option value="host">Host</option>
                <option value="lan">LAN</option>
                <option value="remote_private">Remote Private</option>
                <option value="vpn">VPN</option>
                <option value="cloud">Cloud</option>
              </select>
            </div>
            <div className="field">
              <label>Credential Ref (stored encrypted in Auth & Audit)</label>
              <input
                list="provider-cred-refs"
                value={authRef}
                onChange={(e) => setAuthRef(e.target.value)}
                placeholder="optional-ref-name"
              />
              <datalist id="provider-cred-refs">
                {credentialRefs.map((c) => (
                  <option key={c.ref} value={c.ref}>{c.description || c.masked_preview}</option>
                ))}
              </datalist>
            </div>
            <div className="field">
              <label>Tags (comma-separated)</label>
              <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="fallback, rx7700xt" />
            </div>
          </div>
          <div className="checkbox-row">
            <input type="checkbox" checked={tlsVerify} onChange={(e) => setTlsVerify(e.target.checked)} />
            <span>Verify TLS certificates</span>
          </div>
          <div className="field" style={{ marginTop: "0.5rem" }}>
            <label>Description</label>
            <input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Always-on fallback compute node" />
          </div>
          <div className="btn-row">
            <button onClick={() => setStep(0)}>Back</button>
            <button className="primary" onClick={() => setStep(2)}>Next: Scheduling</button>
          </div>
        </>
      )}

      {step === 2 && (
        <>
          <div className="form-grid">
            <div className="field">
              <label>Priority (higher = preferred)</label>
              <input type="number" value={priority} onChange={(e) => setPriority(Number(e.target.value))} />
            </div>
            <div className="field">
              <label>Max Concurrent Requests</label>
              <input type="number" min={1} value={maxConcurrent} onChange={(e) => setMaxConcurrent(Number(e.target.value))} />
            </div>
            <div className="field">
              <label>GPU Slot Limit</label>
              <input type="number" min={0} value={gpuSlotLimit} onChange={(e) => setGpuSlotLimit(Number(e.target.value))} />
            </div>
            <div className="field">
              <label>Declared VRAM (GB)</label>
              <input value={declaredVram} onChange={(e) => setDeclaredVram(e.target.value)} />
            </div>
          </div>
          <div className="btn-row">
            <label className="checkbox-row"><input type="checkbox" checked={isGpu} onChange={(e) => setIsGpu(e.target.checked)} /> GPU-backed</label>
            <label className="checkbox-row"><input type="checkbox" checked={projectEligible} onChange={(e) => setProjectEligible(e.target.checked)} /> Project eligible</label>
            <label className="checkbox-row"><input type="checkbox" checked={backgroundEligible} onChange={(e) => setBackgroundEligible(e.target.checked)} /> Background eligible</label>
          </div>
          <div className="btn-row">
            <button onClick={() => setStep(1)}>Back</button>
            <button className="primary" onClick={() => setStep(3)}>Next: Validate</button>
          </div>
        </>
      )}

      {step === 3 && (
        <div>
          <p className="muted">
            Resource will be saved in <strong>CONFIGURED (disabled)</strong> state and checked for URL validity, reachability, auth, health endpoint, model discovery, and capabilities.
          </p>
          <div className="btn-row">
            <button onClick={() => setStep(2)}>Back</button>
            <button className="primary" disabled={busy} onClick={createAndValidate}>
              {busy ? "Validating..." : "Save & Run Validation"}
            </button>
          </div>
        </div>
      )}

      {step === 4 && validation && (
        <div>
          <div className={validation.valid ? "success-banner" : "error-banner"}>
            Validation {validation.valid ? "PASSED" : "FAILED"} — state: {validation.state} (still disabled until explicit activation)
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>
              <tbody>
                {Object.entries(validation.checks).map(([k, v]) => (
                  <tr key={k}>
                    <td className="mono">{k}</td>
                    <td><span className={`badge ${v.ok ? "badge-pass" : "badge-fail"}`}>{v.ok ? "OK" : "FAIL"}</span></td>
                    <td className="mono muted">{JSON.stringify(v)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted" style={{ marginTop: "0.6rem" }}>
            Discovered models: <span className="mono">{validation.discovered_models.join(", ") || "none"}</span>
          </p>
          {validation.warnings.length > 0 && (
            <p className="muted">Warnings: {validation.warnings.join(" | ")}</p>
          )}
          <div className="btn-row">
            <button disabled={busy} onClick={createAndValidate}>Re-validate</button>
            <button className="primary" disabled={!validation.valid} onClick={() => setStep(5)}>Next: Activate</button>
          </div>
        </div>
      )}

      {step === 5 && created && (
        <div>
          <p>
            Explicitly activate <strong>{created.display_name}</strong> (<span className="mono">{created.base_url}</span>) into the routing pool?
          </p>
          <div className="btn-row">
            <button onClick={() => setStep(4)}>Back</button>
            <button className="primary" disabled={busy} onClick={activate}>
              {busy ? "Activating..." : "Activate Resource"}
            </button>
            <button onClick={onComplete}>Leave Disabled & Close</button>
          </div>
        </div>
      )}
    </div>
  );
};
