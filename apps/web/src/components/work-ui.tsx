"use client";

import { cx } from "./ui";

const TASK_STYLES: Record<string, string> = {
  queued: "bg-slate-500/20 text-muted",
  planned: "bg-slate-500/20 text-muted",
  planning: "bg-primary/15 text-primary",
  running: "bg-primary/15 text-primary",
  busy: "bg-primary/15 text-primary",
  retrying: "bg-warning/15 text-warning",
  awaiting_approval: "bg-warning/15 text-warning",
  awaiting_node: "bg-primary/15 text-primary",
  dispatched: "bg-primary/15 text-primary",
  leased: "bg-primary/15 text-primary",
  online: "bg-success/15 text-success",
  offline: "bg-slate-500/20 text-muted",
  active: "bg-success/15 text-success",
  pairing: "bg-slate-500/20 text-muted",
  quarantined: "bg-danger/15 text-danger",
  revoked: "bg-danger/15 text-danger",
  blocked: "bg-warning/15 text-warning",
  paused: "bg-warning/15 text-warning",
  completed: "bg-success/15 text-success",
  verified: "bg-success/15 text-success",
  idle: "bg-success/15 text-success",
  failed: "bg-danger/15 text-danger",
  error: "bg-danger/15 text-danger",
  cancelled: "bg-slate-500/20 text-muted",
  disabled: "bg-slate-500/20 text-muted",
  pending: "bg-warning/15 text-warning",
  approved: "bg-success/15 text-success",
  consumed: "bg-success/15 text-success",
  succeeded: "bg-success/15 text-success",
  rejected: "bg-danger/15 text-danger",
  denied: "bg-danger/15 text-danger",
  invalidated: "bg-danger/15 text-danger",
  expired: "bg-slate-500/20 text-muted",
  connected: "bg-success/15 text-success",
  configured: "bg-warning/15 text-warning",
  not_configured: "bg-slate-500/20 text-muted",
  turned_off: "bg-slate-500/20 text-muted",
  not_available: "bg-slate-500/20 text-muted",
  started: "bg-success/15 text-success",
  skipped: "bg-warning/15 text-warning",
};

/** Status pill with text label (never colour alone). Animated dot only for live states. */
export function WorkStatus({ status }: { status: string }) {
  const live = status === "running" || status === "planning" || status === "busy" || status === "leased";
  return (
    <span className={cx("inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium", TASK_STYLES[status] ?? "bg-surface-2 text-muted")}>
      <span aria-hidden className={cx("h-1.5 w-1.5 rounded-full bg-current", live && "animate-pulse")} />
      {status.replace(/_/g, " ")}
    </span>
  );
}

export function Progress({ percent, label }: { percent: number; label: string }) {
  return (
    <div className="flex items-center gap-2">
      <div
        role="progressbar"
        aria-label={label}
        aria-valuenow={percent}
        aria-valuemin={0}
        aria-valuemax={100}
        className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-2"
      >
        <div className="h-full rounded-full bg-primary transition-[width] duration-200" style={{ width: `${percent}%` }} />
      </div>
      <span className="w-10 text-right text-xs text-muted">{percent}%</span>
    </div>
  );
}

export function Prose({ text }: { text: string }) {
  return <div className="text-sm leading-relaxed whitespace-pre-wrap">{text}</div>;
}

export const AGENT_LABELS: Record<string, string> = {
  orchestrator: "Orchestrator",
  research: "Research",
  business: "Business",
  operations: "Operations",
  developer: "Developer",
  communications: "Communications",
  data_analyst: "Data Analyst",
  security_policy: "Security & Policy",
  auditor: "Auditor",
};
