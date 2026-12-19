// Pure layout + aggregation for the agent map, kept separate from rendering so it can be tested.

import type { MapEdge, MapNode } from "./api";

export const MAP_W = 1000;
export const MAP_H = 660;
export const NODE_W = 150;
export const NODE_H = 52;

export type Placed = MapNode & { x: number; y: number };

const ROW = { user: 50, orchestrator: 150, specialists: 300, policy: 450, gateway: 545, local: 625 };

/** Layered layout: user → orchestrator (+ auditor) → specialists → policy gate → tool gateway → local nodes. */
export function layout(nodes: MapNode[]): Placed[] {
  const placed: Placed[] = [];
  const spread = (items: MapNode[], y: number, left = 90, right = MAP_W - 90) => {
    const step = items.length > 1 ? (right - left) / (items.length - 1) : 0;
    items.forEach((n, i) => placed.push({ ...n, x: items.length > 1 ? left + i * step : (left + right) / 2, y }));
  };
  const by = (pred: (n: MapNode) => boolean) => nodes.filter(pred);
  spread(by((n) => n.type === "user"), ROW.user);
  spread(by((n) => n.type === "orchestrator"), ROW.orchestrator);
  spread(by((n) => n.type === "auditor"), ROW.orchestrator, MAP_W - 170, MAP_W - 170);
  spread(by((n) => n.type === "agent"), ROW.specialists);
  spread(by((n) => n.type === "policy_gate"), ROW.policy);
  spread(by((n) => n.type === "gateway"), ROW.gateway);
  spread(by((n) => n.type === "local_node"), ROW.local, 300, MAP_W - 300);
  const known = new Set(placed.map((p) => p.id));
  spread(nodes.filter((n) => !known.has(n.id)), ROW.local, 90, 250);
  return placed;
}

export type EdgeGroup = {
  key: string;
  source: string;
  target: string;
  kind: string;
  structural: boolean;
  live: MapEdge[];
  status: "active" | "waiting" | "failed" | "done" | "idle";
};

const ACTIVE = new Set(["queued", "running", "retrying", "planning", "pending", "leased", "dispatched"]);
const WAITING = new Set(["awaiting_approval", "awaiting_node"]);
const FAILED = new Set(["failed", "denied", "cancelled", "expired"]);

/** Merge structural and live edges per (source, target, kind); compute an overall status for styling. */
export function groupEdges(edges: MapEdge[]): EdgeGroup[] {
  const groups = new Map<string, EdgeGroup>();
  for (const e of edges) {
    const key = `${e.source}->${e.target}:${e.kind}`;
    const g = groups.get(key) ?? { key, source: e.source, target: e.target, kind: e.kind, structural: true, live: [], status: "idle" as const };
    if (!e.structural) {
      g.live.push(e);
      g.structural = false;
    }
    groups.set(key, g);
  }
  for (const g of groups.values()) {
    const statuses = g.live.map((e) => e.status ?? "");
    g.status = statuses.some((s) => ACTIVE.has(s))
      ? "active"
      : statuses.some((s) => WAITING.has(s))
        ? "waiting"
        : statuses.length && statuses.every((s) => FAILED.has(s))
          ? "failed"
          : statuses.length
            ? "done"
            : "idle";
  }
  return [...groups.values()];
}

export type MapFilter = { activeOnly: boolean; placement: "all" | "cloud" | "local"; kind: "all" | "work" | "tools" };

export function applyFilter(nodes: Placed[], groups: EdgeGroup[], f: MapFilter): { nodes: Placed[]; groups: EdgeGroup[] } {
  let gs = groups;
  if (f.kind === "work") gs = gs.filter((g) => ["goal", "delegation", "verification"].includes(g.kind));
  if (f.kind === "tools") gs = gs.filter((g) => ["action_request", "authorized_execution", "leased_job"].includes(g.kind));
  if (f.activeOnly) gs = gs.filter((g) => g.status === "active" || g.status === "waiting");
  let ns = nodes;
  if (f.placement !== "all") {
    ns = ns.filter((n) => (f.placement === "local" ? n.placement === "local" : n.placement !== "local"));
    const ids = new Set(ns.map((n) => n.id));
    gs = gs.filter((g) => ids.has(g.source) && ids.has(g.target));
  }
  return { nodes: ns, groups: gs };
}
