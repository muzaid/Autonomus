// Main navigation. `phase` marks sections not yet implemented; their pages say so honestly
// instead of showing mock data.

export type NavItem = { slug: string; label: string; href: string; phase?: number; summary: string };

export const NAV: NavItem[] = [
  { slug: "overview", label: "Overview", href: "/app", summary: "System status and recent activity" },
  { slug: "chat", label: "AI Chat", href: "/app/chat", summary: "Streaming chat with the orchestrator" },
  { slug: "voice", label: "Voice Assistant", href: "/app/voice", phase: 5, summary: "Push-to-talk voice sessions" },
  { slug: "agents", label: "Agent Center", href: "/app/agents", summary: "Agents, status and the live agent map" },
  { slug: "tasks", label: "Task Manager", href: "/app/tasks", summary: "Task queue, timelines and retries" },
  { slug: "projects", label: "Projects", href: "/app/projects", summary: "Goals, projects and milestones" },
  { slug: "business", label: "Business Operations", href: "/app/business", phase: 7, summary: "KPIs, pipeline and reports" },
  { slug: "research", label: "Research", href: "/app/research", summary: "Source-backed research reports" },
  { slug: "knowledge", label: "Knowledge Base", href: "/app/knowledge", summary: "Documents and memory" },
  { slug: "automations", label: "Automations", href: "/app/automations", phase: 7, summary: "Recurring and scheduled workflows" },
  { slug: "integrations", label: "Integrations", href: "/app/integrations", phase: 7, summary: "Connectors, scopes and health" },
  { slug: "nodes", label: "Local Nodes", href: "/app/nodes", phase: 6, summary: "Enrolled devices and capabilities" },
  { slug: "approvals", label: "Approval Center", href: "/app/approvals", summary: "Review sensitive actions" },
  { slug: "activity", label: "Activity Logs", href: "/app/activity", summary: "Append-only audit trail" },
  { slug: "settings", label: "Settings", href: "/app/settings", summary: "Profile, sessions, users and roles" },
];

export const PENDING_SECTIONS = NAV.filter((n) => n.phase !== undefined);
