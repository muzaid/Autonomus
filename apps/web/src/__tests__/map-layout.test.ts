import { describe, expect, it } from "vitest";
import type { MapEdge, MapNode } from "@/lib/api";
import { applyFilter, groupEdges, layout, MAP_W } from "@/lib/map-layout";

const node = (id: string, type: string, placement = "cloud"): MapNode => ({ id, type, label: id, placement, status: "idle" });
const NODES = [
  node("user", "user"), node("orchestrator", "orchestrator"), node("auditor", "auditor"),
  node("research", "agent"), node("communications", "agent"), node("security_policy", "policy_gate"),
  node("tool_gateway", "gateway"), node("node:1", "local_node", "local"),
];

describe("agent map layout", () => {
  it("places layers top to bottom with the policy gate between agents and the tool gateway", () => {
    const p = Object.fromEntries(layout(NODES).map((n) => [n.id, n]));
    expect(p.user.y).toBeLessThan(p.orchestrator.y);
    expect(p.orchestrator.y).toBeLessThan(p.research.y);
    expect(p.research.y).toBeLessThan(p.security_policy.y);
    expect(p.security_policy.y).toBeLessThan(p.tool_gateway.y);
    expect(p.tool_gateway.y).toBeLessThan(p["node:1"].y);
    expect(p.research.x).not.toBe(p.communications.x);
    expect(Object.values(p).every((n) => n.x > 0 && n.x < MAP_W)).toBe(true);
  });

  it("merges live activity into the structural edge and derives status", () => {
    const edges: MapEdge[] = [
      { source: "orchestrator", target: "research", kind: "delegation", structural: true },
      { source: "orchestrator", target: "research", kind: "delegation", structural: false, status: "completed" },
      { source: "orchestrator", target: "research", kind: "delegation", structural: false, status: "running" },
      { source: "communications", target: "security_policy", kind: "action_request", structural: false, status: "awaiting_approval" },
      { source: "research", target: "security_policy", kind: "action_request", structural: false, status: "denied" },
      { source: "user", target: "orchestrator", kind: "goal", structural: true },
    ];
    const g = Object.fromEntries(groupEdges(edges).map((x) => [x.key, x]));
    expect(g["orchestrator->research:delegation"].live).toHaveLength(2);
    expect(g["orchestrator->research:delegation"].status).toBe("active");
    expect(g["communications->security_policy:action_request"].status).toBe("waiting");
    expect(g["research->security_policy:action_request"].status).toBe("failed");
    expect(g["user->orchestrator:goal"]).toMatchObject({ structural: true, status: "idle" });
  });

  it("filters by activity, connection kind and placement", () => {
    const placed = layout(NODES);
    const groups = groupEdges([
      { source: "orchestrator", target: "research", kind: "delegation", structural: false, status: "completed" },
      { source: "research", target: "security_policy", kind: "action_request", structural: false, status: "running" },
      { source: "tool_gateway", target: "node:1", kind: "leased_job", structural: true },
    ]);
    expect(applyFilter(placed, groups, { activeOnly: true, placement: "all", kind: "all" }).groups.map((g) => g.kind)).toEqual(["action_request"]);
    expect(applyFilter(placed, groups, { activeOnly: false, placement: "all", kind: "work" }).groups.map((g) => g.kind)).toEqual(["delegation"]);
    const local = applyFilter(placed, groups, { activeOnly: false, placement: "local", kind: "all" });
    expect(local.nodes.map((n) => n.id)).toEqual(["node:1"]);
    expect(local.groups).toEqual([]);
  });
});
