export type ModeName = "DAILY_SCHEDULE" | "PROJECT_MODE";

export interface ModeStatus {
  current_mode: ModeName;
  manual_override: boolean;
  reason: string;
  grace_period_seconds: number;
  last_project_activity_at: string | null;
  changed_by: string;
  changed_at: string;
  preempted_background_count?: number;
  idle_seconds_remaining?: number | null;
}

export interface ResourceRecord {
  id: string;
  display_name: string;
  provider_type: string;
  base_url: string;
  health_url: string | null;
  network_location: string;
  tls_verify: boolean;
  auth_ref: string | null;
  declared_vram_gb: number | null;
  is_gpu: boolean;
  priority: number;
  max_concurrent_requests: number;
  gpu_slot_limit: number;
  state: string;
  enabled: boolean;
  paused: boolean;
  pause_reason: string | null;
  background_eligible: boolean;
  project_eligible: boolean;
  description: string;
  supported_models: string[];
  declared_capabilities: Record<string, unknown>;
  observed_capabilities: Record<string, unknown>;
  tags: string[];
  last_health_check_at: string | null;
  last_successful_request_at: string | null;
  last_error: string | null;
  runtime_usage?: {
    active_requests: number;
    active_gpu_slots: number;
    peak_requests: number;
    total_served: number;
  };
}

export interface ValidationResult {
  resource_id: string;
  valid: boolean;
  state: string;
  enabled: boolean;
  checks: Record<string, Record<string, unknown>>;
  discovered_models: string[];
  observed_capabilities: Record<string, unknown>;
  warnings: string[];
  error: string | null;
}

export interface ModelRecord {
  id: string;
  resource_id: string;
  resource_name?: string;
  resource_state?: string;
  provider_model_name: string;
  display_name: string;
  enabled: boolean;
  capabilities: Record<string, unknown>;
}

export interface JobRecord {
  id: string;
  request_type: string;
  workspace: string;
  priority: number;
  workload_class: string;
  requested_model: string | null;
  selected_resource_id: string | null;
  routing_reason: string | null;
  state: string;
  retry_count: number;
  callback_url?: string | null;
  error_text: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface PipelineStep {
  id: string;
  step_index: number;
  name: string;
  state: string;
  selected_resource_id: string | null;
  requires_human_approval: boolean;
  error_text: string | null;
  retry_count: number;
}

export interface HandoffRecord {
  id: string;
  pipeline_id: string;
  author: string;
  workspace: string;
  what_changed: string;
  files_changed: string[];
  handoff_report: string;
  pass_fail: string;
  open_issues: string[];
  recommended_next_action: string;
  created_at: string;
}

export interface PipelineRecord {
  id: string;
  name: string;
  brief: string;
  workspace: string;
  state: string;
  current_step_index: number;
  total_steps: number;
  callback_url?: string | null;
  summary: string | null;
  error_text: string | null;
  steps: PipelineStep[];
  handoffs: HandoffRecord[];
  updated_at: string;
}

export interface ContinuitySummary {
  pipeline_id: string;
  name: string;
  workspace: string;
  state: string;
  completed_steps: string[];
  total_steps: number;
  latest_handoff: HandoffRecord | null;
  open_issues: string[];
  text: string;
  updated_at: string;
}

export interface AuditRecord {
  id: string;
  actor: string;
  actor_type: string;
  action: string;
  target_type: string;
  target_id: string;
  status: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface EventItem {
  id: number;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface CredentialItem {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  revoked: boolean;
  last_used_at: string | null;
  created_at: string;
}

export interface ModelAliasRecord {
  alias: string;
  target_model: string;
  preferred_resource_ids: string[];
  fallback_resource_ids: string[];
  required_capabilities: string[];
  enabled: boolean;
  description: string;
}

export interface ScheduleRecord {
  id: string;
  name: string;
  target_type: string;
  workspace: string;
  priority: number;
  allowed_modes: string[];
  expression: string;
  expression_type: string;
  enabled: boolean;
  last_run_at: string | null;
  next_run_at: string | null;
  last_status: string | null;
}

export interface PersonaRecord {
  id: string;
  name: string;
  role: string;
  system_prompt: string;
  default_model: string | null;
  allowed_tools: string[];
  read_only: boolean;
  timeout_seconds: number;
}

export interface ProviderCredentialItem {
  ref: string;
  description: string;
  masked_preview: string;
  created_at: string;
  updated_at: string;
}

export interface BackupRecord {
  filename: string;
  size_bytes: number;
  checksum_sha256: string;
  schema_version: string;
  label: string;
  created_at: string;
}

export interface AuthProvidersInfo {
  local_enabled: boolean;
  oidc: {
    enabled: boolean;
    provider_name: string;
    login_url: string;
  };
}

export interface CallbackDeliveryRecord {
  delivery_id: string;
  target_type: string;
  target_id: string;
  event_type: string;
  destination_url: string;
  idempotency_key: string | null;
  attempts: number;
  status: string;
  status_code: number | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProjectRecord {
  id: string;
  name: string;
  slug: string;
  description: string;
  category: string;
  workspace_path: string;
  template_id: string | null;
  default_model: string | null;
  continuity_summary: string;
  last_active_at: string;
  file_count: number;
  image_count: number;
  video_count: number;
  thread_count: number;
}

export interface ChatThreadRecord {
  id: string;
  project_id: string;
  title: string;
  model: string | null;
  persona: string;
  updated_at: string;
}

export interface ChatMessageRecord {
  id: string;
  thread_id: string;
  project_id: string;
  role: string;
  content: string;
  tool_calls: Array<{ name: string; arguments: Record<string, unknown> }>;
  tool_result: Record<string, unknown>;
  attachments: string[];
  model_used: string | null;
  resource_id: string | null;
  created_at: string;
}

export interface ProjectArtifact {
  id: string;
  project_id: string;
  relative_path: string;
  artifact_type: string;
  mime_type: string;
  size_bytes: number;
  created_by: string;
  updated_at: string;
}

export interface BuildTemplateRecord {
  id: string;
  name: string;
  slug: string;
  stack: string;
  description: string;
  source_type: string;
  structure_manifest: string[];
  commands: Record<string, string>;
}

export interface KnowledgeEntry {
  id: string;
  category: string;
  title: string;
  content: string;
  tags: string[];
  source: string;
  updated_at: string;
}

export interface ActionProposal {
  id: string;
  project_id: string | null;
  thread_id: string | null;
  proposed_by: string;
  action_type: string;
  target: string;
  impact_summary: string;
  command_preview: string;
  rollback_note: string;
  status: string;
  execution_result: string | null;
  created_at: string;
}

export interface FailoverBriefing {
  last_agy_sync: { actor: string; synced_at: string } | null;
  mode: ModeStatus;
  unhealthy_resources: ResourceRecord[];
  docker_proxy: {
    configured: boolean;
    containers_count: number;
    unhealthy_containers: Array<{ id: string; names: string[]; state: string; status: string }>;
  };
  pending_proposals: ActionProposal[];
  recent_incidents: KnowledgeEntry[];
  active_projects: Array<{ id: string; name: string; continuity_summary: string; last_active_at: string }>;
}
