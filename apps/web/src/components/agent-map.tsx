"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type KeyboardEvent } from "react";
import { knowledge, type AgentMap } from "@/lib/api";
import { MAP_H, MAP_W, NODE_H, NODE_W, applyFilter, groupEdges, layout, type EdgeGroup, type MapFilter, type Placed } from "@/lib/map-layout";
import { useLiveEvents } from "@/lib/realtime";
import { Card, ErrorNote, cx, formatTime } from "./ui";
import { WorkStatus } from "./work-ui";

const EDGE_COLOR: Record<EdgeGroup["status"], string> = {
  active: "var(--primary)",
  waiting: "var(--warning)",
  failed: "var(--danger)",
  done: "var(--success)",
  idle: "var(--border)",
};
const KIND_LABEL: Record<string, string> = {
  goal: "goal",
  delegation: "delegates",
  verification: "verifies",
  action_request: "requests tool",
  authorized_execution: "authorised execution",
  leased_job: "leased job",
};

function nodeFill(n: Placed) {
  if (n.type === "policy_gate") return "rgba(251,191,36,0.12)";
  if (n.type === "gateway") return "rgba(56,189,248,0.10)";
  if (n.placement === "local") return "rgba(74,222,128,0.10)";
  return "var(--surface-2)";
}

function NodeShape({ n, selected, onSelect }: { n: Placed; selected: boolean; onSelect: () => void }) {
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onSelect();
    }
  };
  const busy = n.status === "busy" || (n.workload ?? 0) > 0;
  const stroke = selected ? "var(--primary)" : n.type === "policy_gate" ? "var(--warning)" : "var(--border)";
  const x = n.x - NODE_W / 2;
  const y = n.y - NODE_H / 2;
  return (
    <g role="button" tabIndex={0} aria-label={`${n.label}, ${n.status}${n.workload ? `, ${n.workload} active tasks` : ""}`}
       onClick={onSelect} onKeyDown={onKey} className="cursor-pointer focus:outline-none [&:focus-visible>rect]:stroke-[var(--primary)]">
      {n.type === "policy_gate" ? (
        <polygon
          points={`${n.x - NODE_W / 2},${n.y} ${n.x - NODE_W / 2 + 18},${y} ${n.x + NODE_W / 2 - 18},${y} ${n.x + NODE_W / 2},${n.y} ${n.x + NODE_W / 2 - 18},${y + NODE_H} ${n.x - NODE_W / 2 + 18},${y + NODE_H}`}
          fill={nodeFill(n)} stroke={stroke} strokeWidth={selected ? 2.5 : 1.5}
        />
      ) : (
        <rect x={x} y={y} width={NODE_W} height={NODE_H} rx={12} fill={nodeFill(n)} stroke={stroke}
              strokeWidth={selected ? 2.5 : 1.2} strokeDasharray={n.placement === "local" ? "5 3" : undefined} />
      )}
      <circle cx={x + 14} cy={n.y - 8} r={4}
              fill={n.status === "disabled" || n.status === "paused" ? "var(--muted)" : n.status === "error" ? "var(--danger)" : busy ? "var(--primary)" : "var(--success)"}
              className={busy ? "animate-pulse" : undefined} />
      <text x={x + 26} y={n.y - 4} fill="var(--text)" fontSize={12.5} fontWeight={600}>
        {n.label.length > 19 ? `${n.label.slice(0, 18)}…` : n.label}
      </text>
      <text x={x + 14} y={n.y + 15} fill="var(--muted)" fontSize={10.5}>
        {n.type === "policy_gate" ? "mandatory policy gate" : busy ? `${n.workload} active` : n.status.replaceAll("_", " ")}
        {n.placement === "sandbox" ? " · sandbox" : n.placement === "local" ? " · local" : ""}
      </text>
    </g>
  );
}

function EdgeLine({ g, from, to, selected, onSelect }: { g: EdgeGroup; from: Placed; to: Placed; selected: boolean; onSelect: () => void }) {
  const goingDown = to.y > from.y;
  const sameRow = Math.abs(to.y - from.y) < 5;
  const x1 = from.x, y1 = sameRow ? from.y : from.y + (goingDown ? NODE_H / 2 : -NODE_H / 2);
  const x2 = to.x, y2 = sameRow ? to.y : to.y + (goingDown ? -NODE_H / 2 : NODE_H / 2);
  const x1s = sameRow ? x1 + (to.x > from.x ? NODE_W / 2 : -NODE_W / 2) : x1;
  const x2s = sameRow ? x2 + (to.x > from.x ? -NODE_W / 2 : NODE_W / 2) : x2;
  const midY = (y1 + y2) / 2;
  const d = sameRow ? `M${x1s},${y1} L${x2s},${y2}` : `M${x1},${y1} C${x1},${midY} ${x2},${midY} ${x2},${y2}`;
  const color = EDGE_COLOR[g.status];
  const animated = g.status === "active" || g.status === "waiting";
  return (
    <g role="button" tabIndex={0} aria-label={`${g.source} ${KIND_LABEL[g.kind] ?? g.kind} ${g.target}: ${g.live.length} recent, ${g.status}`}
       onClick={onSelect} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect())}
       className="cursor-pointer focus:outline-none">
      <path d={d} fill="none" stroke="transparent" strokeWidth={14} />
      <path d={d} fill="none" stroke={color} strokeWidth={selected ? 3 : g.structural ? 1.2 : 2}
            strokeDasharray={g.structural ? "4 5" : animated ? "8 6" : undefined} markerEnd={`url(#arrow-${g.status})`}
            className={animated ? "nexus-flow" : undefined} opacity={g.structural ? 0.7 : 1} />
      {g.live.length > 0 && (
        <g transform={`translate(${(x1s + x2s) / 2},${midY})`}>
          <rect x={-11} y={-9} width={22} height={18} rx={9} fill="var(--surface)" stroke={color} />
          <text textAnchor="middle" y={4} fontSize={10} fill="var(--text)">{g.live.length}</text>
        </g>
      )}
    </g>
  );
}

function Inspector({ node, group, onClose }: { node: Placed | null; group: EdgeGroup | null; onClose: () => void }) {
  if (!node && !group) return <p className="text-sm text-muted">Select an agent or a connection to inspect it.</p>;
  return (
    <div className="flex flex-col gap-3 text-sm">
      <div className="flex items-start justify-between gap-2">
        <h3 className="font-semibold">{node ? node.label : `${group!.source} → ${group!.target}`}</h3>
        <button onClick={onClose} className="text-xs text-muted underline hover:text-fg">Close</button>
      </div>
      {node && (
        <dl className="grid grid-cols-[7rem_1fr] gap-y-1.5">
          <dt className="text-muted">Status</dt><dd><WorkStatus status={node.status} /></dd>
          <dt className="text-muted">Type</dt><dd>{node.type.replaceAll("_", " ")} · {node.placement}</dd>
          {node.workload !== undefined && (<><dt className="text-muted">Workload</dt><dd>{node.workload} {node.type === "local_node" ? "open jobs" : "active tasks"}</dd></>)}
          {node.current_task && (
            <>
              <dt className="text-muted">Current task</dt>
              <dd>{node.current_task.goal_id ? <Link className="text-primary hover:underline" href={`/app/projects/${node.current_task.goal_id}`}>{node.current_task.title}</Link> : node.current_task.title}</dd>
            </>
          )}
          {node.type === "local_node" && (
            <>
              <dt className="text-muted">Granted</dt><dd className="font-mono text-xs">{node.capabilities?.join(", ") || "nothing"}</dd>
              <dt className="text-muted">Folders</dt><dd className="font-mono text-xs">{node.roots?.join(", ") || "none"}</dd>
              <dt className="text-muted">Fingerprint</dt><dd className="font-mono text-[11px] break-all">{node.fingerprint ?? "—"}</dd>
              <dt className="text-muted">Manage</dt><dd><Link className="text-primary hover:underline" href="/app/nodes">Local Nodes</Link></dd>
            </>
          )}
          {node.tools && node.tools.length > 0 && (<><dt className="text-muted">Tools</dt><dd className="font-mono text-xs">{node.tools.join(", ")}</dd></>)}
          {node.stats && (<><dt className="text-muted">Runs</dt><dd>{node.stats.executions} ({node.stats.success_rate == null ? "—" : `${Math.round(node.stats.success_rate * 100)}% ok`})</dd></>)}
          {node.last_heartbeat_at !== undefined && (<><dt className="text-muted">Heartbeat</dt><dd>{formatTime(node.last_heartbeat_at)}</dd></>)}
        </dl>
      )}
      {group && (
        <>
          <p className="text-muted">{KIND_LABEL[group.kind] ?? group.kind}{group.structural ? " — permitted path, no recent activity" : ""}</p>
          <ul className="flex max-h-72 flex-col gap-1.5 overflow-y-auto">
            {group.live.slice(0, 30).map((e, i) => (
              <li key={`${e.task_id}-${i}`} className="rounded-ctl border border-line p-2">
                <div className="flex items-center justify-between gap-2">
                  {e.goal_id ? <Link className="truncate text-primary hover:underline" href={`/app/projects/${e.goal_id}`}>{e.title}</Link> : <span className="truncate">{e.title}</span>}
                  <WorkStatus status={e.status ?? "unknown"} />
                </div>
                <p className="text-xs text-muted">{e.tool ? `${e.tool} · policy ${e.decision} · ` : ""}{formatTime(e.updated_at)}</p>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export function AgentMapView() {
  const [data, setData] = useState<AgentMap | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [view, setView] = useState<"graph" | "table">("graph");
  const [filter, setFilter] = useState<MapFilter>({ activeOnly: false, placement: "all", kind: "all" });
  const [selNode, setSelNode] = useState<string | null>(null);
  const [selEdge, setSelEdge] = useState<string | null>(null);

  const load = useCallback(() => knowledge.map().then(setData).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);
  const live = useLiveEvents(useCallback((e) => (e.type === "task_event" || e.type === "approval" || e.type === "agent_status") && void load(), [load]));

  const placed = useMemo(() => layout(data?.nodes ?? []), [data]);
  const groups = useMemo(() => groupEdges(data?.edges ?? []), [data]);
  const { nodes, groups: shown } = useMemo(() => applyFilter(placed, groups, filter), [placed, groups, filter]);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const node = selNode ? byId.get(selNode) ?? null : null;
  const group = selEdge ? shown.find((g) => g.key === selEdge) ?? null : null;

  return (
    <Card>
      <div className="mb-3 flex flex-wrap items-center gap-3 text-sm">
        <div role="tablist" aria-label="Map view" className="flex gap-1">
          {(["graph", "table"] as const).map((v) => (
            <button key={v} role="tab" aria-selected={view === v} onClick={() => setView(v)}
              className={cx("rounded-full border px-3 py-1", view === v ? "border-primary bg-primary/15 text-primary" : "border-line text-muted")}>
              {v === "graph" ? "Map" : "Table"}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-1.5 text-muted">
          <input type="checkbox" checked={filter.activeOnly} onChange={(e) => setFilter({ ...filter, activeOnly: e.target.checked })} />
          Active only
        </label>
        <label className="flex items-center gap-1.5 text-muted">
          Show
          <select value={filter.kind} onChange={(e) => setFilter({ ...filter, kind: e.target.value as MapFilter["kind"] })}
            className="rounded-ctl border border-line bg-canvas px-2 py-1 text-fg">
            <option value="all">all connections</option>
            <option value="work">delegation &amp; verification</option>
            <option value="tools">tool requests</option>
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-muted">
          Placement
          <select value={filter.placement} onChange={(e) => setFilter({ ...filter, placement: e.target.value as MapFilter["placement"] })}
            className="rounded-ctl border border-line bg-canvas px-2 py-1 text-fg">
            <option value="all">cloud + local</option>
            <option value="cloud">cloud</option>
            <option value="local">local</option>
          </select>
        </label>
        <span className="ml-auto text-xs text-muted" role="status">
          {data?.kill_switch && <span className="mr-2 text-danger">Kill switch active</span>}
          {live === "open" ? "● Live" : "Connecting…"} · last 24 h
        </span>
      </div>
      <ErrorNote error={error} />
      {view === "graph" ? (
        <div className="grid gap-4 2xl:grid-cols-[1fr_18rem]">
          <div className="overflow-x-auto rounded-ctl border border-line bg-canvas">
          <svg viewBox={`0 0 ${MAP_W} ${MAP_H}`} className="w-full min-w-[760px]" role="group"
               aria-label="Agent network map. Use Tab to move between agents and connections, Enter to inspect.">
            <defs>
              {(Object.keys(EDGE_COLOR) as EdgeGroup["status"][]).map((s) => (
                <marker key={s} id={`arrow-${s}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0,0 L10,5 L0,10 z" fill={EDGE_COLOR[s]} />
                </marker>
              ))}
            </defs>
            <rect x={10} y={595} width={MAP_W - 20} height={58} rx={10} fill="none" stroke="var(--border)" strokeDasharray="3 4" />
            <text x={22} y={611} fontSize={10} fill="var(--muted)">LOCAL NODES {nodes.some((n) => n.type === "local_node") ? "" : "— none paired (see Local Nodes)"}</text>
            {shown.map((g) => {
              const from = byId.get(g.source), to = byId.get(g.target);
              return from && to ? (
                <EdgeLine key={g.key} g={g} from={from} to={to} selected={selEdge === g.key}
                          onSelect={() => { setSelEdge(g.key); setSelNode(null); }} />
              ) : null;
            })}
            {nodes.map((n) => (
              <NodeShape key={n.id} n={n} selected={selNode === n.id} onSelect={() => { setSelNode(n.id); setSelEdge(null); }} />
            ))}
          </svg>
          </div>
          <aside aria-label="Inspector" className="rounded-ctl border border-line p-3">
            <Inspector node={node} group={group} onClose={() => { setSelNode(null); setSelEdge(null); }} />
            <div className="mt-4 border-t border-line pt-3 text-xs text-muted">
              <p className="mb-1 font-semibold text-fg">Legend</p>
              <p><span style={{ color: "var(--primary)" }}>━</span> running · <span style={{ color: "var(--warning)" }}>━</span> awaiting approval · <span style={{ color: "var(--success)" }}>━</span> done · <span style={{ color: "var(--danger)" }}>━</span> failed/denied</p>
              <p>┄ permitted path with no recent activity. Tools are reachable only through the policy gate.</p>
            </div>
          </aside>
        </div>
      ) : (
        <div className="grid gap-4">
          <table className="w-full text-left text-sm">
            <caption className="mb-2 text-left text-xs text-muted uppercase">Agents and nodes</caption>
            <thead className="text-xs text-muted uppercase"><tr><th scope="col" className="py-1 pr-3">Name</th><th scope="col" className="py-1 pr-3">Type</th><th scope="col" className="py-1 pr-3">Status</th><th scope="col" className="py-1 pr-3">Workload</th><th scope="col" className="py-1">Current task</th></tr></thead>
            <tbody className="divide-y divide-line">
              {nodes.map((n) => (
                <tr key={n.id}><td className="py-1.5 pr-3">{n.label}</td><td className="pr-3 text-muted">{n.type.replaceAll("_", " ")} · {n.placement}</td>
                  <td className="pr-3"><WorkStatus status={n.status} /></td><td className="pr-3">{n.workload ?? "—"}</td><td>{n.current_task?.title ?? "—"}</td></tr>
              ))}
            </tbody>
          </table>
          <table className="w-full text-left text-sm">
            <caption className="mb-2 text-left text-xs text-muted uppercase">Connections</caption>
            <thead className="text-xs text-muted uppercase"><tr><th scope="col" className="py-1 pr-3">From</th><th scope="col" className="py-1 pr-3">To</th><th scope="col" className="py-1 pr-3">Kind</th><th scope="col" className="py-1 pr-3">Recent</th><th scope="col" className="py-1">State</th></tr></thead>
            <tbody className="divide-y divide-line">
              {shown.map((g) => (
                <tr key={g.key}><td className="py-1.5 pr-3">{g.source}</td><td className="pr-3">{g.target}</td><td className="pr-3">{KIND_LABEL[g.kind] ?? g.kind}</td>
                  <td className="pr-3">{g.live.length}</td><td>{g.structural ? "permitted path" : g.status}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
