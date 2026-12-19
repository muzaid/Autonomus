"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, cx, formatTime } from "@/components/ui";
import { AGENT_LABELS, WorkStatus } from "@/components/work-ui";
import { governance, type Approval, type ToolInfo } from "@/lib/api";
import { useLiveEvents } from "@/lib/realtime";

const TIER_STYLE: Record<string, string> = {
  T0: "bg-success/15 text-success",
  T1: "bg-primary/15 text-primary",
  T2: "bg-warning/15 text-warning",
  T3: "bg-danger/15 text-danger",
};

export function RiskBadge({ tier }: { tier: string }) {
  const label = { T0: "Read-only", T1: "Reversible", T2: "External", T3: "High impact" }[tier] ?? tier;
  return <span className={cx("shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold", TIER_STYLE[tier])}>{tier} · {label}</span>;
}

function useNow(ms = 30_000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

function expiresIn(iso: string, now: number) {
  const mins = Math.round((new Date(iso).getTime() - now) / 60000);
  if (mins <= 0) return "expired";
  return mins >= 120 ? `expires in ${Math.round(mins / 60)} h` : `expires in ${mins} min`;
}

function PendingCard({ ap, onDone }: { ap: Approval; onDone: () => void }) {
  const { can } = useSession();
  const now = useNow();
  const [note, setNote] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function decide(kind: "approve" | "reject") {
    setBusy(true);
    setError(null);
    try {
      if (kind === "approve")
        await governance.approve(ap.id, { payload_hash: ap.payload_hash, note: note || undefined, password: password || undefined });
      else await governance.reject(ap.id, note || undefined);
      onDone();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <article aria-labelledby={`ap-${ap.id}`} className="flex flex-col gap-4">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 id={`ap-${ap.id}`} className="font-semibold">{ap.action_summary}</h2>
            <p className="mt-1 text-xs text-muted">
              Requested by {AGENT_LABELS[ap.requested_by_agent] ?? ap.requested_by_agent} · {formatTime(ap.created_at)} ·{" "}
              <span className={new Date(ap.expires_at).getTime() - now < 3600_000 ? "text-warning" : ""}>{expiresIn(ap.expires_at, now)}</span>
            </p>
            {ap.goal_id && (
              <p className="mt-1 text-xs">
                Goal: <Link href={`/app/projects/${ap.goal_id}`} className="text-primary hover:underline">{ap.goal_title}</Link>
                {ap.task_title && <span className="text-muted"> · step “{ap.task_title}”</span>}
              </p>
            )}
          </div>
          <RiskBadge tier={ap.risk_tier} />
        </header>

        <dl className="grid gap-3 text-sm md:grid-cols-2">
          <div>
            <dt className="text-xs text-muted uppercase">Why the agent wants this</dt>
            <dd className="mt-1 whitespace-pre-wrap">{ap.reason || "—"}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted uppercase">What will happen</dt>
            <dd className="mt-1">{ap.consequences}</dd>
          </div>
        </dl>

        <div>
          <p className="text-xs text-muted uppercase">Exact action ({ap.tool_name} v{ap.tool_version})</p>
          <pre className="mt-1 max-h-72 overflow-auto rounded-ctl border border-line bg-canvas p-3 text-xs whitespace-pre-wrap">
            {JSON.stringify(ap.payload.args ?? ap.payload, null, 2)}
          </pre>
          <p className="mt-1 font-mono text-[11px] text-muted" title={ap.payload_hash}>
            Approval is bound to this exact payload · sha256 {ap.payload_hash.slice(0, 16)}…
          </p>
        </div>

        {can("approvals:decide") ? (
          <div className="flex flex-col gap-3 border-t border-line pt-4">
            <label className="flex flex-col gap-1 text-sm text-muted">
              Note (optional, shown to the agent)
              <input aria-label="Decision note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000}
                className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg" />
            </label>
            {ap.step_up_required && (
              <label className="flex flex-col gap-1 text-sm text-muted">
                Re-enter your password to approve this high-impact action
                <input aria-label="Your password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)}
                  className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg" />
              </label>
            )}
            <ErrorNote error={error} />
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => decide("approve")} disabled={busy || (ap.step_up_required && !password)}>Approve this exact action</Button>
              <Button variant="danger" onClick={() => decide("reject")} disabled={busy}>Reject</Button>
            </div>
          </div>
        ) : (
          <p className="text-sm text-muted">Your role can view but not decide approvals.</p>
        )}
      </article>
    </Card>
  );
}

export default function ApprovalsView() {
  const [tab, setTab] = useState<"pending" | "history">("pending");
  const [items, setItems] = useState<Approval[] | null>(null);
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(
    () =>
      governance
        .approvals(tab === "pending" ? "pending" : "approved,rejected,expired,consumed,invalidated")
        .then((p) => setItems(p.items))
        .catch(setError),
    [tab],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    governance.tools().then(setTools).catch(setError);
  }, []);
  const live = useLiveEvents(useCallback((e) => e.type === "approval" && void load(), [load]));

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Approval Center</h1>
          <p className="text-muted">Agents cannot send, publish or delete anything without your decision here.</p>
        </div>
        <span className="text-xs text-muted" role="status">{live === "open" ? "● Live" : "Connecting…"}</span>
      </div>
      <div className="flex gap-2" role="tablist" aria-label="Approvals">
        {(["pending", "history"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}
            className={cx("rounded-full border px-3 py-1 text-sm", tab === t ? "border-primary bg-primary/15 text-primary" : "border-line text-muted hover:bg-surface-2")}>
            {t === "pending" ? "Pending" : "History"}
          </button>
        ))}
      </div>
      <ErrorNote error={error} />
      {!items ? (
        <p className="text-muted">Loading…</p>
      ) : items.length === 0 ? (
        <Card><p className="text-sm text-muted">{tab === "pending" ? "Nothing is waiting for you." : "No decisions yet."}</p></Card>
      ) : tab === "pending" ? (
        items.map((ap) => <PendingCard key={ap.id} ap={ap} onDone={load} />)
      ) : (
        <Card>
          <ul className="divide-y divide-line text-sm">
            {items.map((ap) => (
              <li key={ap.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="min-w-0">
                  <p className="truncate">{ap.action_summary}</p>
                  <p className="text-xs text-muted">
                    {ap.approver_name ? `${ap.approver_name} · ` : ""}{formatTime(ap.decided_at ?? ap.expires_at)}
                    {ap.decision_note && ` · “${ap.decision_note}”`}
                  </p>
                </div>
                <span className="flex items-center gap-2"><RiskBadge tier={ap.risk_tier} /><WorkStatus status={ap.status} /></span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card title="What agents are allowed to do">
        <ul className="flex flex-col gap-3 text-sm">
          {tools.map((t) => (
            <li key={t.name} className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="font-mono">{t.name}{!t.configured && <span className="ml-2 font-sans text-xs text-warning">not configured</span>}</p>
                <p className="text-xs text-muted">{t.description} Used by: {t.agents.map((a) => AGENT_LABELS[a] ?? a).join(", ") || "nobody"}.</p>
              </div>
              <RiskBadge tier={t.risk_tier} />
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
