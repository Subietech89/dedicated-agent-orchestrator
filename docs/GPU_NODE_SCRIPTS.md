# On-Demand GPU Node Pause / Drain / Resume Scripts

Use `deploy/gpu-node-toggle.sh` (Linux/macOS) or `deploy/gpu-node-toggle.ps1` (Windows) to cleanly pause an opportunistic GPU node (such as a Gaming PC running Ollama or LM Studio) before gaming or heavy local work, and resume it afterward.

While paused, the orchestrator automatically routes new requests to your always-on fallback node (e.g., Node 1) without failing or corrupting state.

## 1. Create a Scoped API Key

In **Control Plane → Settings → API Keys**, create a dedicated key with only:
- `read` (for `status`, `toggle`, and `drain-then-pause` polling)
- `control` (for `pause`, `drain`, and `resume`)

Do **not** grant `admin` to a desktop gaming script.

## 2. Linux / macOS (`deploy/gpu-node-toggle.sh`)

```bash
export ORCHESTRATOR_URL="https://orchestrator.lan.example"
export ORCHESTRATOR_API_KEY="orch_your_scoped_key"
export ORCHESTRATOR_RESOURCE_ID="node-2-gaming-pc"

./deploy/gpu-node-toggle.sh status
./deploy/gpu-node-toggle.sh drain-then-pause --reason "Launching game" --timeout 60
./deploy/gpu-node-toggle.sh resume
./deploy/gpu-node-toggle.sh toggle
```

For self-signed LAN certificates, pass `--insecure`.

## 3. Windows (`deploy/gpu-node-toggle.ps1`)

```powershell
$env:ORCHESTRATOR_URL = "https://orchestrator.lan.example"
$env:ORCHESTRATOR_API_KEY = "orch_your_scoped_key"
$env:ORCHESTRATOR_RESOURCE_ID = "node-2-gaming-pc"

.\deploy\gpu-node-toggle.ps1 -Action status
.\deploy\gpu-node-toggle.ps1 -Action drain-then-pause -Reason "Launching game" -TimeoutSeconds 60
.\deploy\gpu-node-toggle.ps1 -Action resume
.\deploy\gpu-node-toggle.ps1 -Action toggle
```

### Desktop Shortcut / Playnite / Steam Pre-Launch Hook

- **Windows Shortcut Target:**
  ```text
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Tools\gpu-node-toggle.ps1" -Action toggle
  ```
- **Playnite Global Pre/Post-Game Script:**
  - Before starting game: `gpu-node-toggle.ps1 -Action drain-then-pause -Reason "Gaming"`
  - After exiting game: `gpu-node-toggle.ps1 -Action resume`
- **Steam Launch Options (Linux):**
  ```text
  sh -c 'ORCHESTRATOR_URL=... ORCHESTRATOR_API_KEY=... ORCHESTRATOR_RESOURCE_ID=node-2-gaming-pc /path/to/gpu-node-toggle.sh drain-then-pause; %command%; ORCHESTRATOR_URL=... ORCHESTRATOR_API_KEY=... ORCHESTRATOR_RESOURCE_ID=node-2-gaming-pc /path/to/gpu-node-toggle.sh resume'
  ```

## Supported Actions

| Action | Behavior |
| --- | --- |
| `status` | Prints current state, paused flag, and active in-flight requests |
| `pause` | Immediately stops routing new work to the node |
| `drain` | Marks the node draining so in-flight work completes without accepting new work |
| `drain-then-pause` | Drains until `active_requests == 0` (or timeout), then pauses |
| `resume` | Returns the node to active routing |
| `toggle` | Resumes if paused; pauses if active |
