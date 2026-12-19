"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AgentMapView } from "@/components/agent-map";
import { useSession } from "@/components/session";
import { Card, ErrorNote, formatTime } from "@/components/ui";
import { WorkStatus } from "@/components/work-ui";
import { work, type Agent } from "@/lib/api";
import { useLiveEvents } from "@/lib/realtime";

export default function AgentsPage() {
  const { can } = useSession();
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(() => work.agents().then(setAgents).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);
  const live = useLiveEvents(useCallback((e) => e.type === "agent_status" && void load(), [load]));

  async function toggle(a: Agent) {
    try {
      await work.updateAgent(a.name, { enabled: !a.enabled });
      await load();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Agent Center</h1>
          <p className="text-muted">Live status from the task engine. Every tool request passes the policy gate.</p>
        </div>
        <span className="text-xs text-muted" role="status">{live === "open" ? "● Live" : "Connecting…"}</span>
      </div>
      <ErrorNote error={error} />
      <section aria-labelledby="map-heading">
        <h2 id="map-heading" className="mb-2 text-lg font-semibold">Agent network</h2>
        <AgentMapView />
      </section>
      <h2 className="text-lg font-semibold">Agents</h2>
      <div className="grid gap-4 md:grid-cols-2">
        {agents?.map((a) => (
          <Card key={a.id}>
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="font-semibold">{a.display_name}</h2>
                <p className="text-xs text-muted uppercase">{a.type.replaceAll("_", " ")} · {a.placement}</p>
              </div>
              <WorkStatus status={a.status} />
            </div>
            <p className="mt-3 text-sm">{a.description}</p>
            <dl className="mt-3 grid grid-cols-3 gap-2 text-center text-xs">
              <div className="rounded-ctl bg-surface-2 p-2"><dt className="text-muted">Runs</dt><dd className="text-base">{a.stats.executions}</dd></div>
              <div className="rounded-ctl bg-surface-2 p-2"><dt className="text-muted">Success</dt><dd className="text-base">{a.stats.success_rate == null ? "—" : `${Math.round(a.stats.success_rate * 100)}%`}</dd></div>
              <div className="rounded-ctl bg-surface-2 p-2"><dt className="text-muted">Tokens</dt><dd className="text-base">{(a.stats.input_tokens + a.stats.output_tokens).toLocaleString()}</dd></div>
            </dl>
            <div className="mt-3 text-sm">
              <p className="text-xs text-muted uppercase">Current work</p>
              {a.current_tasks.length === 0 ? (
                <p className="text-muted">None</p>
              ) : (
                <ul>
                  {a.current_tasks.map((t) => (
                    <li key={t.id} className="flex items-center justify-between gap-2">
                      {t.goal_id ? <Link className="truncate text-primary hover:underline" href={`/app/projects/${t.goal_id}`}>{t.title}</Link> : <span className="truncate">{t.title}</span>}
                      <WorkStatus status={t.status} />
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div className="mt-3 flex items-center justify-between text-xs text-muted">
              <span>Model: {String(a.model_settings.model ?? "provider default")} · effort {String(a.model_settings.effort ?? "default")}</span>
              {can("agents:manage") && a.name !== "orchestrator" && (
                <button className="underline hover:text-fg" onClick={() => toggle(a)}>{a.enabled ? "Disable" : "Enable"}</button>
              )}
            </div>
            <p className="mt-1 text-xs text-muted">Last heartbeat {formatTime(a.last_heartbeat_at)}</p>
          </Card>
        ))}
      </div>
    </div>
  );
}
