// Formatting helpers for the Business Operations page (pure, unit-tested).

import type { DealStage, Kpi, KpiStatus } from "@/lib/api";

export const STAGES: { key: DealStage; label: string }[] = [
  { key: "lead", label: "Lead" },
  { key: "qualified", label: "Qualified" },
  { key: "proposal", label: "Proposal" },
  { key: "negotiation", label: "Negotiation" },
  { key: "won", label: "Won" },
  { key: "lost", label: "Lost" },
];

export const KPI_STATUS_LABEL: Record<KpiStatus, string> = {
  on_track: "on target",
  off_track: "off target",
  no_target: "no target set",
  no_data: "no values yet",
};

/** "12,500 USD · 3,000 EUR" — totals stay per currency; nothing is converted. */
export function formatMoney(values: Record<string, number>): string {
  const parts = Object.entries(values)
    .filter(([, v]) => v !== 0)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([c, v]) => `${Math.round(v).toLocaleString("en-US")} ${c}`);
  return parts.length ? parts.join(" · ") : "—";
}

export function formatKpiValue(k: Pick<Kpi, "unit">, v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number.isInteger(v) ? v.toLocaleString("en-US") : v.toLocaleString("en-US", { maximumFractionDigits: 2 });
  if (!k.unit) return n;
  return k.unit === "%" ? `${n}%` : `${n} ${k.unit}`;
}

/** Is a change good news? Depends on whether higher or lower is better. */
export function changeTone(direction: "up" | "down", change: number | null): "good" | "bad" | "flat" {
  if (!change) return "flat";
  return (change > 0) === (direction === "up") ? "good" : "bad";
}

/** Polyline points for a small trend line in a width x height box, padded so the stroke isn't clipped. */
export function sparkline(values: number[], width = 120, height = 32, pad = 3): string {
  if (values.length < 2) return "";
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  return values
    .map((v, i) => {
      const x = pad + (i * (width - 2 * pad)) / (values.length - 1);
      const y = height - pad - ((v - lo) * (height - 2 * pad)) / span;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}
