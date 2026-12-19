"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { Card, ErrorNote, StatusBadge, formatTime } from "@/components/ui";
import { governance, nexus, work, type Agent, type AuditEvent, type Health } from "@/lib/api";
import { NAV } from "@/lib/nav";

export default function OverviewPage() {
  const { me, can } = useSession();
  const [health, setHealth] = useState<Health | null>(null);
  const [events, setEvents] = useState<AuditEvent[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [running, setRunning] = useState<number | null>(null);
  const [pending, setPending] = useState<number | null>(null);

  useEffect(() => {
    nexus.health().then(setHealth).catch(setError);
    if (can("agents:read")) work.agents().then(setAgents).catch(setError);
    if (can("approvals:read")) governance.approvals().then((p) => setPending(p.total)).catch(setError);
    if (can("tasks:read"))
      work
        .tasks("?limit=1&status=running,queued,retrying,planning")
        .then((p) => setRunning(p.total))
        .catch(setError);
    if (can("audit:read"))
      nexus
        .audit("?limit=8")
        .then((p) => setEvents(p.items))
        .catch(setError);
  }, [can]);

  const built = NAV.filter((n) => !n.phase).length;

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Welcome back, {me.display_name}</h1>
        <p className="text-muted">
          {me.workspace.name} · signed in as <span className="capitalize">{me.role}</span>
        </p>
      </div>
      <ErrorNote error={error} />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card title="NEXUS status">
          {health ? <StatusBadge status={health.status} /> : <span className="text-muted">checking…</span>}
          <p className="mt-2 text-xs text-muted">{health ? `${health.environment} · v${health.version}` : ""}</p>
        </Card>
        <Card title="AI provider">
          {health ? <StatusBadge status={health.components.llm?.status ?? "unknown"} /> : "…"}
          <p className="mt-2 text-xs text-muted">{health?.components.llm?.detail}</p>
        </Card>
        <Card title="Agents">
          {agents ? (
            <>
              <p className="text-2xl font-semibold">
                {agents.filter((a) => a.status === "busy").length}
                <span className="text-sm font-normal text-muted"> busy of {agents.filter((a) => a.enabled).length} enabled</span>
              </p>
              <p className="mt-1 text-xs text-muted">{running ?? "…"} tasks active or queued</p>
            </>
          ) : (
            <span className="text-muted">…</span>
          )}
        </Card>
        <Card title="Pending approvals">
          <p className="text-2xl font-semibold">{pending ?? "…"}</p>
          <Link href="/app/approvals" className="mt-1 inline-block text-xs text-primary hover:underline">Open Approval Center →</Link>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="System health" className="lg:col-span-1">
          <ul className="flex flex-col gap-3 text-sm">
            {health &&
              Object.entries(health.components).map(([name, c]) => (
                <li key={name} className="flex items-start justify-between gap-3">
                  <div>
                    <p className="capitalize">{name}</p>
                    {c.detail && <p className="text-xs text-muted">{c.detail}</p>}
                  </div>
                  <div className="text-right">
                    <StatusBadge status={c.status} />
                    {c.latency_ms != null && <p className="text-xs text-muted">{c.latency_ms} ms</p>}
                  </div>
                </li>
              ))}
          </ul>
        </Card>

        <Card title="Recent activity" className="lg:col-span-2">
          {!can("audit:read") ? (
            <p className="text-sm text-muted">Your role cannot view the audit trail.</p>
          ) : !events ? (
            <p className="text-sm text-muted">Loading…</p>
          ) : events.length === 0 ? (
            <p className="text-sm text-muted">No activity yet.</p>
          ) : (
            <ul className="divide-y divide-line text-sm">
              {events.map((e) => (
                <li key={e.id} className="flex items-center justify-between gap-3 py-2">
                  <span className="font-mono text-xs">{e.action}</span>
                  <span className="flex items-center gap-3">
                    <StatusBadge status={e.outcome} />
                    <time className="text-xs text-muted" dateTime={e.created_at}>
                      {formatTime(e.created_at)}
                    </time>
                  </span>
                </li>
              ))}
            </ul>
          )}
          {can("audit:read") && (
            <Link href="/app/activity" className="mt-3 inline-block text-sm text-primary hover:underline">
              View all activity →
            </Link>
          )}
        </Card>
      </div>

      <Card title="Build progress">
        <p className="text-sm text-muted">
          {built} of {NAV.length} sections are live. Sections marked “soon” in the navigation are not yet implemented.
        </p>
      </Card>
    </div>
  );
}
