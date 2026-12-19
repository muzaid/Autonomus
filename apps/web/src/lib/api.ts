// Typed client for the NEXUS API. Auth uses httpOnly cookies set by the API; this module never
// stores tokens in JS-accessible storage.

export type ComponentHealth = { status: string; detail?: string | null; latency_ms?: number | null };
export type Health = {
  status: string;
  version: string;
  environment: string;
  components: Record<string, ComponentHealth>;
};
export type Me = {
  id: string;
  email: string;
  display_name: string;
  role: string;
  status: string;
  created_at: string;
  last_login_at: string | null;
  workspace: { id: string; name: string };
  permissions: string[];
};
export type User = Omit<Me, "workspace" | "permissions">;
export type Page<T> = { items: T[]; total: number; limit: number; offset: number };
export type AuditEvent = {
  id: string;
  actor_type: string;
  actor_id: string | null;
  action: string;
  resource_type: string | null;
  resource_id: string | null;
  outcome: string;
  payload_hash: string | null;
  details: Record<string, unknown>;
  ip: string | null;
  request_id: string | null;
  created_at: string;
};
export type AuthSession = {
  id: string;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  ip: string | null;
  user_agent: string | null;
  current: boolean;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

type FetchLike = typeof fetch;
let fetchImpl: FetchLike = (...args) => fetch(...args);
export function setFetch(f: FetchLike) {
  fetchImpl = f;
}

async function raw(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("X-Requested-With", "nexus"); // CSRF guard required by the API for cookie auth
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return fetchImpl(path, { ...init, headers, credentials: "same-origin" });
}

let refreshing: Promise<boolean> | null = null;
async function tryRefresh(): Promise<boolean> {
  refreshing ??= raw("/api/v1/auth/refresh", { method: "POST" })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => {
      setTimeout(() => (refreshing = null), 0);
    });
  return refreshing;
}

export async function api<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  let res = await raw(path, init);
  // A rejected re-entered password (code reauth_failed) is not an expired session: never refresh and
  // resend it, which would repeat the failed attempt.
  if (res.status === 401 && retry && !path.startsWith("/api/v1/auth/")
      && (await res.clone().json().catch(() => null))?.error?.code !== "reauth_failed") {
    if (await tryRefresh()) res = await raw(path, init);
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  const body = text ? JSON.parse(text) : undefined;
  if (!res.ok) {
    const err = body?.error ?? {};
    let message: string = err.message ?? res.statusText;
    if (err.code === "validation_error" && Array.isArray(err.details)) {
      // Turn [{loc: ["body","email"], msg}] into "email: msg" so users know which field to fix.
      message = err.details
        .map((d: { loc?: unknown[]; msg?: string }) => `${String(d.loc?.at(-1) ?? "field")}: ${d.msg ?? "invalid"}`)
        .join("; ");
    }
    throw new ApiError(res.status, err.code ?? "http_error", message, err.details);
  }
  return body as T;
}

export const nexus = {
  authStatus: () => api<{ initialised: boolean; bootstrap_token_required: boolean }>("/api/v1/auth/status"),
  authProviders: () => api<{ password: boolean; oidc: { enabled: boolean; name: string } }>("/api/v1/auth/providers"),
  login: (email: string, password: string) =>
    api<{ user: Me }>("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  bootstrap: (b: {
    workspace_name: string;
    email: string;
    display_name: string;
    password: string;
    bootstrap_token?: string;
  }) => api<{ user: Me }>("/api/v1/auth/bootstrap", { method: "POST", body: JSON.stringify(b) }),
  logout: () => api<void>("/api/v1/auth/logout", { method: "POST" }),
  me: () => api<Me>("/api/v1/users/me"),
  updateMe: (b: { display_name?: string }) =>
    api<Me>("/api/v1/users/me", { method: "PATCH", body: JSON.stringify(b) }),
  changePassword: (current_password: string, new_password: string) =>
    api<void>("/api/v1/users/me/password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    }),
  sessions: () => api<AuthSession[]>("/api/v1/users/me/sessions"),
  revokeSession: (id: string) => api<void>(`/api/v1/users/me/sessions/${id}`, { method: "DELETE" }),
  users: () => api<Page<User>>("/api/v1/users?limit=200"),
  createUser: (b: { email: string; display_name: string; password: string; role: string }) =>
    api<User>("/api/v1/users", { method: "POST", body: JSON.stringify(b) }),
  updateUser: (id: string, b: { role?: string; status?: string }) =>
    api<User>(`/api/v1/users/${id}`, { method: "PATCH", body: JSON.stringify(b) }),
  audit: (q = "") => api<Page<AuditEvent>>(`/api/v1/audit/events${q}`),
  health: () => api<Health>("/api/v1/system/health/ready"),
};

// ---------------------------------------------------------------- Phase 2: goals, tasks, agents, chat

export type TaskEvent = {
  id: string;
  task_id: string;
  event_type: string;
  from_status: string | null;
  to_status: string | null;
  actor_type: string;
  actor_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};
export type Task = {
  id: string;
  goal_id: string | null;
  parent_task_id: string | null;
  title: string;
  kind: "plan" | "execute" | "synthesize";
  agent_name: string | null;
  step_key: string | null;
  status: string;
  priority: number;
  attempts: number;
  max_attempts: number;
  error: string | null;
  input: Record<string, unknown>;
  output: Record<string, unknown> | null;
  next_run_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
  depends_on: string[];
};
export type Execution = {
  id: string;
  task_id: string | null;
  status: string;
  model: string | null;
  input_tokens: number;
  output_tokens: number;
  error: string | null;
  started_at: string;
  finished_at: string | null;
};
export type TaskDetail = Task & { events: TaskEvent[]; executions: Execution[]; tool_calls: ToolCall[] };
export type Plan = {
  understanding: string;
  clarifications_needed: string[];
  steps: { key: string; title: string; agent: string; instructions: string; depends_on: string[] }[];
};
export type FinalReport = {
  summary: string;
  report: string;
  criteria: { criterion: string; met: boolean; evidence: string }[];
  next_steps: string[];
};
export type Goal = {
  id: string;
  title: string;
  objective: string;
  success_criteria: string[];
  constraints: string[];
  status: string;
  status_reason: string | null;
  require_plan_review: boolean;
  plan: Plan | null;
  clarifications: { question: string; answer: string }[];
  final_report: FinalReport | null;
  conversation_id: string | null;
  created_at: string;
  updated_at: string;
  progress: { steps_total: number; steps_done: number; percent: number };
};
export type GoalDetail = Goal & { tasks: Task[] };
export type Agent = {
  id: string;
  name: string;
  display_name: string;
  type: string;
  description: string;
  responsibilities: string;
  placement: string;
  capabilities: string[];
  allowed_tools: string[];
  assignable: boolean;
  status: string;
  enabled: boolean;
  model_settings: Record<string, unknown>;
  limits: Record<string, unknown>;
  last_heartbeat_at: string | null;
  current_tasks: { id: string; title: string; status: string; goal_id: string | null }[];
  stats: { executions: number; succeeded: number; failed: number; success_rate: number | null; input_tokens: number; output_tokens: number };
};
export type Conversation = { id: string; title: string; channel: string; created_at: string; updated_at: string };
export type Message = {
  id: string;
  conversation_id: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  agent_name: string | null;
  meta: Record<string, unknown>;
  created_at: string;
};
export type GoalInput = {
  title: string;
  objective: string;
  success_criteria?: string[];
  constraints?: string[];
  require_plan_review?: boolean;
  conversation_id?: string;
};

const post = (body?: unknown) =>
  ({ method: "POST", body: body === undefined ? undefined : JSON.stringify(body) }) as RequestInit;

export const work = {
  goals: () => api<Page<Goal>>("/api/v1/goals?limit=200"),
  goal: (id: string) => api<GoalDetail>(`/api/v1/goals/${id}`),
  createGoal: (b: GoalInput) => api<GoalDetail>("/api/v1/goals", post(b)),
  goalAction: (id: string, action: "start" | "pause" | "resume" | "cancel") =>
    api<GoalDetail>(`/api/v1/goals/${id}/${action}`, post(undefined)),
  clarify: (id: string, answers: { question: string; answer: string }[]) =>
    api<GoalDetail>(`/api/v1/goals/${id}/clarify`, post({ answers })),
  tasks: (q = "") => api<Page<Task>>(`/api/v1/tasks${q}`),
  task: (id: string) => api<TaskDetail>(`/api/v1/tasks/${id}`),
  taskAction: (id: string, action: "retry" | "cancel") => api<TaskDetail>(`/api/v1/tasks/${id}/${action}`, post(undefined)),
  agents: () => api<Agent[]>("/api/v1/agents"),
  updateAgent: (name: string, b: Record<string, unknown>) =>
    api<Agent>(`/api/v1/agents/${name}`, { method: "PATCH", body: JSON.stringify(b) }),
  conversations: () => api<Page<Conversation>>("/api/v1/conversations?limit=100"),
  createConversation: () => api<Conversation>("/api/v1/conversations", post({})),
  deleteConversation: (id: string) => api<void>(`/api/v1/conversations/${id}`, { method: "DELETE" }),
  messages: (id: string) => api<Message[]>(`/api/v1/conversations/${id}/messages`),
  wsTicket: () => api<{ ticket: string; expires_in: number }>("/api/v1/ws/ticket", post(undefined)),
};

/** WebSocket URL for an API path. Uses NEXT_PUBLIC_NEXUS_WS_URL when set, otherwise this origin. */
export function wsUrl(path: string, ticket: string): string {
  const base =
    process.env.NEXT_PUBLIC_NEXUS_WS_URL ??
    (typeof window !== "undefined" ? `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}` : "");
  return `${base}${path}?ticket=${encodeURIComponent(ticket)}`;
}

// ---------------------------------------------------------------- Phase 3: tools, approvals, kill switch

export type ToolCall = {
  id: string;
  tool_name: string;
  agent_name: string | null;
  args: Record<string, unknown>;
  status: string;
  policy_decision: { decision?: string; reasons?: string[]; risk_tier?: string };
  result: Record<string, unknown> | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
};
export type Approval = {
  id: string;
  task_id: string | null;
  goal_id: string | null;
  goal_title: string | null;
  task_title: string | null;
  tool_name: string;
  tool_version: string;
  action_summary: string;
  reason: string;
  consequences: string;
  payload: { args?: Record<string, unknown> } & Record<string, unknown>;
  payload_hash: string;
  risk_tier: "T0" | "T1" | "T2" | "T3";
  requested_by_agent: string;
  status: string;
  step_up_required: boolean;
  approver_id: string | null;
  approver_name: string | null;
  decision_note: string | null;
  expires_at: string;
  decided_at: string | null;
  created_at: string;
};
export type ToolInfo = {
  name: string;
  description: string;
  risk_tier: string;
  risk_description: string;
  required_permissions: string[];
  requires_approval: boolean;
  requires_step_up: boolean;
  configured: boolean;
  agents: string[];
};
export type KillSwitch = { active: boolean; since: string | null; reason: string | null };

export const governance = {
  approvals: (status = "pending") => api<Page<Approval>>(`/api/v1/approvals?status=${status}&limit=100`),
  approve: (id: string, b: { payload_hash: string; note?: string; password?: string }) =>
    api<Approval>(`/api/v1/approvals/${id}/approve`, { method: "POST", body: JSON.stringify(b) }),
  reject: (id: string, note?: string) =>
    api<Approval>(`/api/v1/approvals/${id}/reject`, { method: "POST", body: JSON.stringify({ note }) }),
  tools: () => api<ToolInfo[]>("/api/v1/tools"),
  killSwitch: () => api<KillSwitch>("/api/v1/system/kill-switch"),
  setKillSwitch: (active: boolean, reason?: string) =>
    api<KillSwitch>("/api/v1/system/kill-switch", { method: "POST", body: JSON.stringify({ active, reason }) }),
};

// ---------------------------------------------------------------- Phase 4: map, memory, knowledge, research

export type MapNode = {
  id: string;
  type: "user" | "orchestrator" | "agent" | "policy_gate" | "auditor" | "gateway" | "local_node" | string;
  label: string;
  placement: "cloud" | "sandbox" | "local" | string;
  status: string;
  workload?: number;
  current_task?: { id: string; title: string; status: string; goal_id: string | null } | null;
  tools?: string[];
  last_heartbeat_at?: string | null;
  stats?: Agent["stats"];
  capabilities?: string[];
  roots?: string[];
  fingerprint?: string | null;
};
export type MapEdge = {
  source: string;
  target: string;
  kind: "goal" | "delegation" | "verification" | "action_request" | "authorized_execution" | "leased_job" | string;
  structural: boolean;
  task_id?: string | null;
  goal_id?: string | null;
  title?: string;
  status?: string;
  tool?: string;
  decision?: string;
  updated_at?: string;
};
export type AgentMap = { nodes: MapNode[]; edges: MapEdge[]; generated_at: string; kill_switch: boolean };

export type Memory = {
  id: string;
  content: string;
  scope: "short_term" | "long_term" | "knowledge";
  kind: "preference" | "project" | "goal" | "decision" | "fact";
  private: boolean;
  source_type: string;
  source_ref: string | null;
  confidence: number;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
};
export type KnowledgeDoc = {
  id: string;
  title: string;
  mime_type: string;
  size_bytes: number;
  status: string;
  meta: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  created_by_agent: string | null;
  text_content?: string | null;
};
export type SearchMode = "auto" | "keyword" | "semantic";
export type SearchResponse = {
  query: string;
  mode: "keyword" | "semantic" | "hybrid";
  note: string | null;
  semantic_available: boolean;
  results: SearchHit[];
};
export type SearchHit = { type: "memory" | "document"; id: string; title: string; snippet: string; score: number; meta: Record<string, unknown> };
export type Source = {
  id: string;
  url: string;
  final_url: string | null;
  title: string | null;
  status: string;
  http_status: number | null;
  error: string | null;
  excerpt: string;
  agent: string | null;
  task_title: string;
  goal_id: string | null;
  goal_title: string | null;
  fetched_at: string;
};
export type MemoryInput = {
  content: string;
  kind?: Memory["kind"];
  scope?: Memory["scope"];
  private?: boolean;
  retention_days?: number;
};

const json = (method: string, body?: unknown) =>
  ({ method, body: body === undefined ? undefined : JSON.stringify(body) }) as RequestInit;

export const knowledge = {
  map: (hours = 24) => api<AgentMap>(`/api/v1/agents/map?hours=${hours}`),
  memories: (q = "") => api<Page<Memory>>(`/api/v1/memory?limit=200${q ? `&q=${encodeURIComponent(q)}` : ""}`),
  addMemory: (b: MemoryInput) => api<Memory>("/api/v1/memory", json("POST", b)),
  updateMemory: (id: string, b: Partial<MemoryInput> & { confidence?: number }) => api<Memory>(`/api/v1/memory/${id}`, json("PATCH", b)),
  deleteMemory: (id: string) => api<void>(`/api/v1/memory/${id}`, json("DELETE")),
  deleteAllMine: () => api<{ deleted: number }>("/api/v1/memory", json("DELETE")),
  exportMemory: () => api<{ exported_at: string; count: number; memories: Memory[] }>("/api/v1/memory/export"),
  documents: () => api<Page<KnowledgeDoc>>("/api/v1/knowledge/documents?limit=200"),
  document: (id: string) => api<KnowledgeDoc>(`/api/v1/knowledge/documents/${id}`),
  addDocument: (b: { title: string; content: string; mime_type: string }) =>
    api<KnowledgeDoc>("/api/v1/knowledge/documents", json("POST", b)),
  deleteDocument: (id: string) => api<void>(`/api/v1/knowledge/documents/${id}`, json("DELETE")),
  search: (q: string, mode: SearchMode = "auto") =>
    api<SearchResponse>(`/api/v1/knowledge/search?q=${encodeURIComponent(q)}&mode=${mode}`),
  sources: () => api<{ sources: Source[] }>("/api/v1/research/sources"),
};

// ---------------------------------------------------------------- Phase 5: voice

export type VoiceProviderName = "browser" | "openai_compatible";
export type VoiceSession = {
  id: string;
  conversation_id: string | null;
  status: string;
  mode: "push_to_talk" | "hands_free";
  stt_provider: VoiceProviderName;
  tts_provider: VoiceProviderName;
  voice: string | null;
  transcript_retention: "keep" | "30d" | "none";
  audio_retention: string;
  started_at: string;
  ended_at: string | null;
  meta: Record<string, unknown>;
};
export type VoiceProviders = {
  stt: { name: VoiceProviderName; available: boolean | "client"; note: string }[];
  tts: { name: VoiceProviderName; available: boolean | "client"; note: string }[];
  server_voices: string[];
  audio_retention: string;
};

export const voiceApi = {
  providers: () => api<VoiceProviders>("/api/v1/voice/providers"),
  start: (b: Partial<Pick<VoiceSession, "mode" | "stt_provider" | "tts_provider" | "voice" | "transcript_retention">>) =>
    api<VoiceSession>("/api/v1/voice/sessions", { method: "POST", body: JSON.stringify(b) }),
  update: (id: string, b: Partial<Pick<VoiceSession, "mode" | "voice" | "transcript_retention">>) =>
    api<VoiceSession>(`/api/v1/voice/sessions/${id}`, { method: "PATCH", body: JSON.stringify(b) }),
  end: (id: string) => api<VoiceSession>(`/api/v1/voice/sessions/${id}/end`, { method: "POST" }),
  sessions: () => api<Page<VoiceSession>>("/api/v1/voice/sessions"),
  session: (id: string) => api<VoiceSession & { messages: Message[] }>(`/api/v1/voice/sessions/${id}`),
  deleteTranscript: (id: string) => api<{ deleted: number }>(`/api/v1/voice/sessions/${id}/transcript`, { method: "DELETE" }),
};

// ---------------------------------------------------------------- Phase 6: local nodes

export type NodeRoot = { name: string; path: string; writable: boolean };
export type LocalNode = {
  id: string;
  name: string;
  status: "pairing" | "pending" | "active" | "paused" | "quarantined" | "revoked" | string;
  status_reason: string | null;
  online: boolean;
  fingerprint: string | null;
  platform: string | null;
  agent_version: string | null;
  capabilities: string[];
  allowed_paths: NodeRoot[];
  reported_capabilities: string[];
  reported_paths: NodeRoot[];
  enrollment_expires_at: string | null;
  registered_at: string | null;
  approved_at: string | null;
  last_seen_at: string | null;
  revoked_at: string | null;
  created_at: string;
  open_jobs: number;
};
export type NodeJob = {
  id: string;
  node_id: string;
  task_id: string | null;
  tool_execution_id: string | null;
  tool: string | null;
  capability: string;
  args: Record<string, unknown>;
  status: string;
  error: string | null;
  has_receipt: boolean;
  created_at: string;
  expires_at: string;
  leased_at: string | null;
  lease_expires_at: string | null;
  finished_at: string | null;
};
export type NodeCatalog = {
  capabilities: { code: string; description: string }[];
  server_public_key: string;
  server_fingerprint: string;
};
export type NodeGrant = { capabilities: string[]; roots: { name: string; writable: boolean }[]; password?: string };

export const nodesApi = {
  catalog: () => api<NodeCatalog>("/api/v1/local-nodes/capabilities"),
  list: (includeRevoked = false) => api<LocalNode[]>(`/api/v1/local-nodes?include_revoked=${includeRevoked}`),
  create: (name: string) =>
    api<{ node: LocalNode; pairing_code: string; expires_at: string }>("/api/v1/local-nodes", json("POST", { name })),
  approve: (id: string, b: NodeGrant & { fingerprint: string }) => api<LocalNode>(`/api/v1/local-nodes/${id}/approve`, json("POST", b)),
  scope: (id: string, b: NodeGrant) => api<LocalNode>(`/api/v1/local-nodes/${id}/scope`, json("PUT", b)),
  action: (id: string, action: "pause" | "resume" | "quarantine" | "revoke", b: { reason?: string; password?: string } = {}) =>
    api<LocalNode>(`/api/v1/local-nodes/${id}/${action}`, json("POST", b)),
  jobs: (nodeId?: string) => api<Page<NodeJob>>(`/api/v1/local-nodes/jobs?limit=50${nodeId ? `&node_id=${nodeId}` : ""}`),
};

// ---------------------------------------------------------------- integrations (Phase 7)

export type JsonSchemaProp = {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: string[];
  items?: { type?: string };
  anyOf?: { type?: string }[];
  minimum?: number;
  maximum?: number;
};
export type IntegrationScope = { key: string; label: string; risk_tier: string; description: string };
export type Connector = {
  key: string;
  name: string;
  category: string;
  description: string;
  available: boolean;
  unavailable_reason: string | null;
  config_schema: { properties: Record<string, JsonSchemaProp>; required?: string[] };
  secret_fields: { key: string; label: string; required: boolean; help: string }[];
  scopes: IntegrationScope[];
  test_note: string;
  setup_steps: string[];
  docs_url: string | null;
  tools: { name: string; risk_tier: string; scope: string; description: string }[];
};
export type IntegrationState = {
  connector: string;
  source: "workspace" | "environment" | null;
  status: "not_configured" | "configured" | "connected" | "error";
  enabled: boolean;
  display_name: string;
  config: Record<string, unknown>;
  scopes: string[];
  secrets_set: string[];
  health_detail: string | null;
  last_checked_at: string | null;
  last_error: string | null;
  updated_at: string | null;
  tools: { name: string; risk_tier: string; scope: string; granted: boolean; agents: string[] }[];
};
export type IntegrationSave = {
  config: Record<string, unknown>;
  secrets: Record<string, string>;
  clear_secrets?: string[];
  scopes: string[];
  password: string;
};

export const integrationsApi = {
  catalog: () => api<Connector[]>("/api/v1/integrations/catalog"),
  list: () => api<IntegrationState[]>("/api/v1/integrations"),
  save: (key: string, b: IntegrationSave) => api<IntegrationState>(`/api/v1/integrations/${key}`, json("PUT", b)),
  test: (key: string) =>
    api<{ ok: boolean; detail: string; integration: IntegrationState }>(`/api/v1/integrations/${key}/test`, json("POST", {})),
  disable: (key: string) => api<IntegrationState>(`/api/v1/integrations/${key}/disable`, json("POST", {})),
  enable: (key: string, password: string) =>
    api<IntegrationState>(`/api/v1/integrations/${key}/enable`, json("POST", { password })),
  disconnect: (key: string) => api<void>(`/api/v1/integrations/${key}`, { method: "DELETE" }),
};

// ---------------------------------------------------------------- automations (Phase 8)

export type AutomationSchedule =
  | { kind: "interval"; every_minutes: number }
  | { kind: "daily"; time: string; timezone: string }
  | { kind: "weekly"; days: number[]; time: string; timezone: string };
export type AutomationRun = {
  id: string;
  trigger: "schedule" | "manual";
  status: "started" | "skipped" | "failed";
  detail: string | null;
  goal_id: string | null;
  scheduled_for: string | null;
  created_at: string;
};
export type Automation = {
  id: string;
  name: string;
  objective: string;
  success_criteria: string[];
  constraints: string[];
  require_plan_review: boolean;
  schedule: AutomationSchedule;
  schedule_text: string;
  enabled: boolean;
  paused_reason: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  run_count: number;
  owner: { id: string; display_name: string | null };
  can_edit: boolean;
  can_pause: boolean;
  runs?: AutomationRun[];
};
export type AutomationInput = {
  name: string;
  objective: string;
  success_criteria: string[];
  constraints: string[];
  require_plan_review: boolean;
  schedule: AutomationSchedule;
};

export const automationsApi = {
  list: () => api<Automation[]>("/api/v1/automations"),
  get: (id: string) => api<Automation>(`/api/v1/automations/${id}`),
  create: (b: AutomationInput) => api<Automation>("/api/v1/automations", json("POST", b)),
  update: (id: string, b: Partial<AutomationInput>) => api<Automation>(`/api/v1/automations/${id}`, json("PATCH", b)),
  pause: (id: string, reason?: string) => api<Automation>(`/api/v1/automations/${id}/pause`, json("POST", { reason })),
  resume: (id: string) => api<Automation>(`/api/v1/automations/${id}/resume`, json("POST", {})),
  run: (id: string) =>
    api<{ run: { id: string; status: string; detail: string | null; goal_id: string | null }; automation: Automation }>(
      `/api/v1/automations/${id}/run`, json("POST", {})),
  remove: (id: string) => api<void>(`/api/v1/automations/${id}`, { method: "DELETE" }),
};

// ---------------------------------------------------------------- business hub

export type BusinessProfile = {
  business_name: string;
  description: string;
  customers: string;
  offerings: string;
  operating_cadence: string;
  currency: string;
  updated_at: string | null;
  set: boolean;
};
export type KpiStatus = "on_track" | "off_track" | "no_target" | "no_data";
export type Kpi = {
  id: string;
  name: string;
  description: string;
  unit: string;
  direction: "up" | "down";
  target: number | null;
  cadence: "weekly" | "monthly";
  archived: boolean;
  latest: { value: number; period_end: string; note: string } | null;
  previous: { value: number; period_end: string } | null;
  change: number | null;
  status: KpiStatus;
  history: { id: string; value: number; period_end: string; note: string; source: string }[];
};
export type DealStage = "lead" | "qualified" | "proposal" | "negotiation" | "won" | "lost";
export type Deal = {
  id: string;
  title: string;
  company: string;
  contact_name: string;
  contact_email: string;
  stage: DealStage;
  value: number | null;
  currency: string;
  owner: { id: string; display_name: string } | null;
  next_step: string;
  next_step_due: string | null;
  overdue: boolean;
  notes: string;
  closed_at: string | null;
  updated_at: string;
};
export type PipelineSummary = {
  stages: Record<DealStage, { count: number; value: Record<string, number> }>;
  open_count: number;
  open_value: Record<string, number>;
  overdue_next_steps: number;
};
export type BusinessDecision = { kind: string; text: string; id: string; since: string | null };
export type BusinessOverview = {
  profile: BusinessProfile;
  kpis: Kpi[];
  pipeline: PipelineSummary;
  decisions: BusinessDecision[];
  goals: { active: number; finished_this_week: number; verified_this_week: number };
  drafts: { id: string; title: string; kind: string; agent: string | null; updated_at: string }[];
};
export type KpiInput = { name: string; description?: string; unit?: string; direction?: "up" | "down"; target?: number | null; cadence?: "weekly" | "monthly" };
export type DealInput = Partial<Omit<Deal, "id" | "owner" | "overdue" | "closed_at" | "updated_at">> & { title?: string };

export const businessApi = {
  overview: () => api<BusinessOverview>("/api/v1/business/overview"),
  saveProfile: (b: Partial<BusinessProfile>) => api<BusinessProfile>("/api/v1/business/profile", json("PUT", b)),
  kpis: () => api<Kpi[]>("/api/v1/business/kpis"),
  createKpi: (b: KpiInput) => api<Kpi>("/api/v1/business/kpis", json("POST", b)),
  updateKpi: (id: string, b: Partial<KpiInput> & { archived?: boolean }) => api<Kpi>(`/api/v1/business/kpis/${id}`, json("PATCH", b)),
  recordValue: (id: string, b: { value: number; period_end?: string; note?: string }) =>
    api<Kpi>(`/api/v1/business/kpis/${id}/values`, json("POST", b)),
  deals: () => api<{ stages: DealStage[]; deals: Deal[]; summary: PipelineSummary }>("/api/v1/business/deals"),
  createDeal: (b: DealInput) => api<Deal>("/api/v1/business/deals", json("POST", b)),
  updateDeal: (id: string, b: DealInput) => api<Deal>(`/api/v1/business/deals/${id}`, json("PATCH", b)),
  deleteDeal: (id: string) => api<void>(`/api/v1/business/deals/${id}`, { method: "DELETE" }),
  report: (days = 7) => api<{ report: unknown; markdown: string }>(`/api/v1/business/report?days=${days}`),
  saveReport: (days = 7) => api<{ document_id: string; title: string }>(`/api/v1/business/report/save?days=${days}`, json("POST", {})),
};
