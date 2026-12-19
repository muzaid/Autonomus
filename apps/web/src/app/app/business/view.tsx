"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, cx, formatTime } from "@/components/ui";
import { Prose } from "@/components/work-ui";
import {
  businessApi,
  type BusinessOverview,
  type BusinessProfile,
  type Deal,
  type DealStage,
  type Kpi,
  type PipelineSummary,
} from "@/lib/api";
import { KPI_STATUS_LABEL, STAGES, changeTone, formatKpiValue, formatMoney, sparkline } from "@/lib/business";

type Tab = "overview" | "pipeline" | "kpis" | "report" | "profile";
const TABS: { key: Tab; label: string }[] = [
  { key: "overview", label: "Overview" },
  { key: "pipeline", label: "Pipeline" },
  { key: "kpis", label: "KPIs" },
  { key: "report", label: "Weekly report" },
  { key: "profile", label: "Business profile" },
];

const STATUS_STYLE: Record<string, string> = {
  on_track: "bg-success/15 text-success",
  off_track: "bg-danger/15 text-danger",
  no_target: "bg-surface-2 text-muted",
  no_data: "bg-surface-2 text-muted",
};

function useAsync<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const reload = useCallback(() => {
    load().then((d) => { setData(d); setError(null); }).catch(setError);
  }, [load]);
  useEffect(reload, [reload]);
  return { data, error, reload };
}

// ----------------------------------------------------------------- KPI card

function KpiCard({ k, onRecord }: { k: Kpi; onRecord?: () => void }) {
  const values = k.history.map((h) => h.value);
  const tone = changeTone(k.direction, k.change);
  return (
    <article aria-labelledby={`kpi-${k.id}`} className="flex flex-col gap-2 rounded-card border border-line bg-surface p-4">
      <header className="flex items-start justify-between gap-2">
        <h3 id={`kpi-${k.id}`} className="text-sm font-medium">{k.name}</h3>
        <span className={cx("rounded-full px-2 py-0.5 text-xs font-medium", STATUS_STYLE[k.status])}>{KPI_STATUS_LABEL[k.status]}</span>
      </header>
      <p className="text-2xl font-semibold tabular-nums">{formatKpiValue(k, k.latest?.value)}</p>
      <p className="text-xs text-muted">
        {k.target !== null ? `Target ${formatKpiValue(k, k.target)} · ${k.direction === "up" ? "higher" : "lower"} is better` : "No target"}
        {k.change !== null && (
          <span className={cx("ml-1", tone === "good" && "text-success", tone === "bad" && "text-danger")}>
            · {k.change > 0 ? "+" : ""}{formatKpiValue(k, k.change)} vs previous
          </span>
        )}
      </p>
      {values.length > 1 && (
        <svg viewBox="0 0 120 32" className="h-8 w-full" preserveAspectRatio="none" role="img"
          aria-label={`${k.name} trend: ${k.history.map((h) => formatKpiValue(k, h.value)).join(", ")}`}>
          <polyline points={sparkline(values)} fill="none" stroke="currentColor" strokeWidth="1.5"
            className="text-primary" vectorEffect="non-scaling-stroke" />
        </svg>
      )}
      <p className="text-xs text-muted">
        {k.latest ? `Latest for ${formatTime(k.latest.period_end).split(",")[0]}` : "Record the first value to start tracking."}
      </p>
      {onRecord && <Button variant="ghost" className="self-start" onClick={onRecord}>Record value</Button>}
    </article>
  );
}

function RecordValueForm({ k, onDone }: { k: Kpi; onDone: () => void }) {
  const [value, setValue] = useState("");
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [note, setNote] = useState("");
  const [error, setError] = useState<unknown>(null);
  async function submit(e: FormEvent) {
    e.preventDefault();
    const n = Number(value);
    if (value.trim() === "" || !Number.isFinite(n)) return setError(new Error("Enter a number"));
    try {
      await businessApi.recordValue(k.id, { value: n, period_end: new Date(`${date}T12:00:00`).toISOString(), note });
      onDone();
    } catch (err) {
      setError(err);
    }
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-2 rounded-ctl border border-line p-3">
      <div className="w-36"><Field id={`v-${k.id}`} label={`${k.name}${k.unit ? ` (${k.unit})` : ""}`} inputMode="decimal" value={value} onChange={(e) => setValue(e.target.value)} /></div>
      <div className="w-40"><Field id={`d-${k.id}`} label="For date" type="date" value={date} onChange={(e) => setDate(e.target.value)} /></div>
      <div className="min-w-48 flex-1"><Field id={`n-${k.id}`} label="Note (optional)" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} /></div>
      <Button type="submit">Save value</Button>
      <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>
      <div className="w-full"><ErrorNote error={error} /></div>
    </form>
  );
}

// ----------------------------------------------------------------- overview

function Overview({ go }: { go: (t: Tab) => void }) {
  const load = useCallback(() => businessApi.overview(), []);
  const { data, error, reload } = useAsync<BusinessOverview>(load);
  const [recording, setRecording] = useState<string | null>(null);
  const { can } = useSession();
  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="text-sm text-muted">Loading…</p>;
  const p = data.pipeline;
  return (
    <div className="flex flex-col gap-6">
      {!data.profile.set && (
        <p className="rounded-ctl border border-line px-3 py-2 text-sm text-muted">
          Start with the <button className="text-primary underline" onClick={() => go("profile")}>business profile</button> so
          agents understand what the business does, then define a few KPIs.
        </p>
      )}
      <section aria-label="Needs a decision" className="flex flex-col gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">Needs a decision</h2>
        {data.decisions.length === 0 ? <p className="text-sm text-muted">Nothing is waiting on you.</p> : (
          <ul className="flex flex-col gap-1.5 text-sm">
            {data.decisions.slice(0, 8).map((d) => (
              <li key={`${d.kind}-${d.id}`} className="rounded-ctl border border-line px-3 py-2">
                {d.kind === "approval" ? <Link className="text-primary underline" href="/app/approvals">{d.text}</Link>
                  : d.kind === "plan_review" || d.kind === "clarification" ? <Link className="text-primary underline" href={`/app/projects/${d.id}`}>{d.text}</Link>
                    : d.text}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-label="KPIs" className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">KPIs</h2>
          <Button variant="ghost" onClick={() => go("kpis")}>Manage KPIs</Button>
        </div>
        {data.kpis.length === 0 ? <p className="text-sm text-muted">No KPIs defined yet.</p> : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {data.kpis.map((k) => <KpiCard key={k.id} k={k} onRecord={can("business:write") ? () => setRecording(k.id) : undefined} />)}
          </div>
        )}
        {recording && data.kpis.find((k) => k.id === recording) && (
          <RecordValueForm k={data.kpis.find((k) => k.id === recording)!} onDone={() => { setRecording(null); reload(); }} />
        )}
      </section>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Pipeline">
          <dl className="grid grid-cols-2 gap-3 text-sm">
            <div><dt className="text-xs text-muted uppercase">Open deals</dt><dd className="text-xl font-semibold">{p.open_count}</dd></div>
            <div><dt className="text-xs text-muted uppercase">Open value</dt><dd className="font-semibold">{formatMoney(p.open_value)}</dd></div>
            <div><dt className="text-xs text-muted uppercase">Won (all time)</dt><dd>{p.stages.won.count} · {formatMoney(p.stages.won.value)}</dd></div>
            <div><dt className="text-xs text-muted uppercase">Overdue next steps</dt><dd className={cx(p.overdue_next_steps > 0 && "text-warning")}>{p.overdue_next_steps}</dd></div>
          </dl>
          <p className="mt-2 text-xs text-muted">Recorded deal values, not weighted by any probability.</p>
        </Card>
        <Card title="Goals">
          <dl className="grid grid-cols-2 gap-3 text-sm">
            <div><dt className="text-xs text-muted uppercase">In progress</dt><dd className="text-xl font-semibold">{data.goals.active}</dd></div>
            <div><dt className="text-xs text-muted uppercase">Finished this week</dt><dd className="text-xl font-semibold">{data.goals.finished_this_week}</dd></div>
            <div><dt className="text-xs text-muted uppercase">Verified this week</dt><dd>{data.goals.verified_this_week}</dd></div>
          </dl>
          <Link href="/app/projects" className="mt-2 inline-block text-sm text-primary underline">Open goals</Link>
        </Card>
        <Card title="Drafts for review">
          {data.drafts.length === 0 ? <p className="text-sm text-muted">No drafts yet. Agents save drafts here for you to review.</p> : (
            <ul className="flex flex-col gap-1.5 text-sm">
              {data.drafts.slice(0, 6).map((d) => (
                <li key={d.id} className="flex justify-between gap-2">
                  <span className="truncate" title={d.title}>{d.title}</span>
                  <span className="shrink-0 text-xs text-muted">{d.kind === "report" ? "report" : d.agent ?? "draft"}</span>
                </li>
              ))}
            </ul>
          )}
          <Link href="/app/knowledge" className="mt-2 inline-block text-sm text-primary underline">Open in Knowledge Base</Link>
        </Card>
      </div>
      <p className="text-xs text-muted">
        Calendar views (marketing and meetings) need a calendar connection, which isn&apos;t available yet. Customer data comes from
        the pipeline below, not from a CRM.
      </p>
    </div>
  );
}

// ----------------------------------------------------------------- pipeline

function DealForm({ initial, onSave, onCancel, onDelete }: {
  initial?: Deal; onSave: (b: Record<string, unknown>) => Promise<void>; onCancel: () => void; onDelete?: () => Promise<void>;
}) {
  const [f, setF] = useState({
    title: initial?.title ?? "", company: initial?.company ?? "", contact_name: initial?.contact_name ?? "",
    contact_email: initial?.contact_email ?? "", stage: (initial?.stage ?? "lead") as DealStage,
    value: initial?.value?.toString() ?? "", currency: initial?.currency ?? "USD", next_step: initial?.next_step ?? "",
    next_step_due: initial?.next_step_due?.slice(0, 10) ?? "", notes: initial?.notes ?? "",
  });
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF((x) => ({ ...x, [k]: e.target.value }));
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSave({
        ...f, value: f.value.trim() === "" ? null : Number(f.value), currency: f.currency.toUpperCase(),
        next_step_due: f.next_step_due ? new Date(`${f.next_step_due}T12:00:00`).toISOString() : null,
      });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={submit} className="grid gap-3 rounded-ctl border border-line bg-canvas/40 p-4 md:grid-cols-2">
      <Field id="deal-title" label="Deal" value={f.title} onChange={set("title")} maxLength={200} required />
      <Field id="deal-company" label="Company" value={f.company} onChange={set("company")} maxLength={200} />
      <Field id="deal-contact" label="Contact name" value={f.contact_name} onChange={set("contact_name")} maxLength={200} />
      <Field id="deal-email" label="Contact email" type="email" value={f.contact_email} onChange={set("contact_email")} />
      <div className="flex flex-col gap-1.5">
        <label htmlFor="deal-stage" className="text-sm text-muted">Stage</label>
        <select id="deal-stage" value={f.stage} onChange={set("stage")} className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg">
          {STAGES.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </select>
      </div>
      <div className="grid grid-cols-[1fr_6rem] gap-2">
        <Field id="deal-value" label="Value (optional)" inputMode="decimal" value={f.value} onChange={set("value")} />
        <Field id="deal-currency" label="Currency" value={f.currency} maxLength={3} onChange={set("currency")} />
      </div>
      <Field id="deal-next" label="Next step" value={f.next_step} onChange={set("next_step")} maxLength={300} />
      <Field id="deal-due" label="Next step due" type="date" value={f.next_step_due} onChange={set("next_step_due")} />
      <div className="flex flex-col gap-1.5 md:col-span-2">
        <label htmlFor="deal-notes" className="text-sm text-muted">Notes</label>
        <textarea id="deal-notes" rows={2} value={f.notes} onChange={set("notes")}
          className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm text-fg focus:border-primary focus:outline-none" />
      </div>
      <div className="md:col-span-2"><ErrorNote error={error} /></div>
      <div className="flex flex-wrap gap-2 md:col-span-2">
        <Button type="submit" disabled={busy || !f.title.trim()}>{initial ? "Save deal" : "Add deal"}</Button>
        <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
        {onDelete && <Button type="button" variant="danger" className="ml-auto" onClick={() => onDelete().catch(setError)}>Delete deal</Button>}
      </div>
    </form>
  );
}

function Pipeline() {
  const { can } = useSession();
  const load = useCallback(() => businessApi.deals(), []);
  const { data, error, reload } = useAsync<{ stages: DealStage[]; deals: Deal[]; summary: PipelineSummary }>(load);
  const [editing, setEditing] = useState<Deal | "new" | null>(null);
  const [moveError, setMoveError] = useState<unknown>(null);
  const byStage = useMemo(() => {
    const m = new Map<DealStage, Deal[]>(STAGES.map((s) => [s.key, []]));
    for (const d of data?.deals ?? []) m.get(d.stage)?.push(d);
    return m;
  }, [data]);
  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="text-sm text-muted">Loading…</p>;
  const write = can("business:write");

  async function move(d: Deal, stage: DealStage) {
    try {
      await businessApi.updateDeal(d.id, { stage });
      setMoveError(null);
      reload();
    } catch (err) {
      setMoveError(err);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted">
          {data.summary.open_count} open · {formatMoney(data.summary.open_value)} · every stage change is recorded for the weekly report
        </p>
        {write && editing === null && <Button onClick={() => setEditing("new")}>Add deal</Button>}
      </div>
      {editing === "new" && (
        <DealForm onCancel={() => setEditing(null)} onSave={async (b) => { await businessApi.createDeal(b); setEditing(null); reload(); }} />
      )}
      {editing && editing !== "new" && (
        <DealForm initial={editing} onCancel={() => setEditing(null)}
          onSave={async (b) => { await businessApi.updateDeal(editing.id, b); setEditing(null); reload(); }}
          onDelete={can("business:manage") ? async () => { await businessApi.deleteDeal(editing.id); setEditing(null); reload(); } : undefined} />
      )}
      <ErrorNote error={moveError} />
      <div className="grid gap-3 overflow-x-auto md:grid-cols-3 xl:grid-cols-6">
        {STAGES.map((s) => {
          const deals = byStage.get(s.key) ?? [];
          return (
            <section key={s.key} aria-label={`${s.label} stage`} className="flex min-w-52 flex-col gap-2 rounded-card border border-line bg-surface p-3">
              <header className="flex items-baseline justify-between">
                <h3 className="text-sm font-semibold">{s.label}</h3>
                <span className="text-xs text-muted">{deals.length} · {formatMoney(data.summary.stages[s.key].value)}</span>
              </header>
              {deals.length === 0 && <p className="text-xs text-muted">None</p>}
              {deals.map((d) => (
                <article key={d.id} className="flex flex-col gap-1 rounded-ctl border border-line bg-canvas p-2 text-sm">
                  <button className="text-left font-medium hover:underline" onClick={() => write && setEditing(d)} disabled={!write}>{d.title}</button>
                  {d.company && <p className="text-xs text-muted">{d.company}</p>}
                  {d.value !== null && <p className="text-xs tabular-nums">{formatMoney({ [d.currency]: d.value })}</p>}
                  {d.next_step && (
                    <p className={cx("text-xs", d.overdue ? "text-warning" : "text-muted")}>
                      Next: {d.next_step}{d.next_step_due && ` · ${formatTime(d.next_step_due).split(",")[0]}`}{d.overdue && " (overdue)"}
                    </p>
                  )}
                  {write && (
                    <label className="mt-1 flex items-center gap-1 text-xs text-muted">
                      <span className="sr-only">Move {d.title} to stage</span>
                      <select value={d.stage} onChange={(e) => move(d, e.target.value as DealStage)}
                        className="w-full rounded-ctl border border-line bg-surface px-2 py-1 text-xs text-fg">
                        {STAGES.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
                      </select>
                    </label>
                  )}
                </article>
              ))}
            </section>
          );
        })}
      </div>
    </div>
  );
}

// ----------------------------------------------------------------- KPIs

function KpiForm({ onSave, onCancel, initial }: { onSave: (b: Record<string, unknown>) => Promise<void>; onCancel: () => void; initial?: Kpi }) {
  const [name, setName] = useState(initial?.name ?? "");
  const [unit, setUnit] = useState(initial?.unit ?? "");
  const [target, setTarget] = useState(initial?.target?.toString() ?? "");
  const [direction, setDirection] = useState<"up" | "down">(initial?.direction ?? "up");
  const [cadence, setCadence] = useState<"weekly" | "monthly">(initial?.cadence ?? "weekly");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [error, setError] = useState<unknown>(null);
  return (
    <form className="grid gap-3 rounded-ctl border border-line bg-canvas/40 p-4 md:grid-cols-3" onSubmit={async (e) => {
      e.preventDefault();
      if (target.trim() !== "" && !Number.isFinite(Number(target))) return setError(new Error("Target must be a number"));
      try {
        await onSave({ name, unit, direction, cadence, description, target: target.trim() === "" ? null : Number(target) });
      } catch (err) {
        setError(err);
      }
    }}>
      <Field id="kpi-name" label="Name" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} placeholder="e.g. Monthly revenue" />
      <Field id="kpi-unit" label="Unit (optional)" value={unit} maxLength={20} onChange={(e) => setUnit(e.target.value)} placeholder="USD, %, customers" />
      <Field id="kpi-target" label="Target (optional)" inputMode="decimal" value={target} onChange={(e) => setTarget(e.target.value)} />
      <div className="flex flex-col gap-1.5">
        <label htmlFor="kpi-dir" className="text-sm text-muted">Better when</label>
        <select id="kpi-dir" value={direction} onChange={(e) => setDirection(e.target.value as "up" | "down")} className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg">
          <option value="up">Higher</option><option value="down">Lower</option>
        </select>
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="kpi-cad" className="text-sm text-muted">Reviewed</label>
        <select id="kpi-cad" value={cadence} onChange={(e) => setCadence(e.target.value as "weekly" | "monthly")} className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg">
          <option value="weekly">Weekly</option><option value="monthly">Monthly</option>
        </select>
      </div>
      <Field id="kpi-desc" label="How it's measured (optional)" value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />
      <div className="md:col-span-3"><ErrorNote error={error} /></div>
      <div className="flex gap-2 md:col-span-3">
        <Button type="submit" disabled={!name.trim()}>{initial ? "Save KPI" : "Add KPI"}</Button>
        <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}

function Kpis() {
  const { can } = useSession();
  const load = useCallback(() => businessApi.kpis(), []);
  const { data, error, reload } = useAsync<Kpi[]>(load);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<Kpi | null>(null);
  const [recording, setRecording] = useState<Kpi | null>(null);
  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="text-sm text-muted">Loading…</p>;
  const manage = can("business:manage");
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted">Values are recorded by people; NEXUS never fills them in or estimates them.</p>
        {manage && !adding && <Button onClick={() => setAdding(true)}>Add KPI</Button>}
      </div>
      {adding && <KpiForm onCancel={() => setAdding(false)} onSave={async (b) => { await businessApi.createKpi(b as never); setAdding(false); reload(); }} />}
      {editing && <KpiForm initial={editing} onCancel={() => setEditing(null)} onSave={async (b) => { await businessApi.updateKpi(editing.id, b); setEditing(null); reload(); }} />}
      {recording && <RecordValueForm k={recording} onDone={() => { setRecording(null); reload(); }} />}
      {data.length === 0 && !adding && <Card><p className="text-sm text-muted">No KPIs yet.{manage ? " Add the few numbers you review every week or month." : ""}</p></Card>}
      <div className="grid gap-3 md:grid-cols-2">
        {data.map((k) => (
          <div key={k.id} className="flex flex-col gap-2">
            <KpiCard k={k} onRecord={can("business:write") ? () => setRecording(k) : undefined} />
            {k.history.length > 0 && (
              <details className="text-sm">
                <summary className="cursor-pointer text-muted">History ({k.history.length})</summary>
                <table className="mt-2 w-full text-left text-xs">
                  <caption className="sr-only">{k.name} values</caption>
                  <thead className="text-muted"><tr><th className="py-1">For date</th><th>Value</th><th>Note</th></tr></thead>
                  <tbody>
                    {[...k.history].reverse().map((h) => (
                      <tr key={h.id} className="border-t border-line"><td className="py-1">{formatTime(h.period_end).split(",")[0]}</td>
                        <td className="tabular-nums">{formatKpiValue(k, h.value)}</td><td className="text-muted">{h.note}</td></tr>
                    ))}
                  </tbody>
                </table>
              </details>
            )}
            {manage && (
              <div className="flex gap-2">
                <Button variant="ghost" onClick={() => setEditing(k)}>Edit</Button>
                <Button variant="ghost" onClick={async () => { await businessApi.updateKpi(k.id, { archived: true }); reload(); }}>Archive</Button>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

// ----------------------------------------------------------------- report

function Report() {
  const { can } = useSession();
  const [days, setDays] = useState(7);
  const load = useCallback(() => businessApi.report(days), [days]);
  const { data, error } = useAsync<{ report: unknown; markdown: string }>(load);
  const [saved, setSaved] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<unknown>(null);
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="report-days" className="text-sm text-muted">Period</label>
          <select id="report-days" value={days} onChange={(e) => { setDays(Number(e.target.value)); setSaved(null); }}
            className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg">
            <option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option>
          </select>
        </div>
        {data && (
          <a className="rounded-ctl border border-line px-4 py-2 text-sm hover:bg-surface-2" download={`operating-report-${days}d.md`}
            href={`data:text/markdown;charset=utf-8,${encodeURIComponent(data.markdown)}`}>Download Markdown</a>
        )}
        {data && can("business:write") && (
          <Button variant="ghost" onClick={async () => {
            try {
              const r = await businessApi.saveReport(days);
              setSaved(r.title);
              setSaveError(null);
            } catch (err) {
              setSaveError(err);
            }
          }}>Save as draft</Button>
        )}
      </div>
      {saved && <p role="status" className="text-sm text-success">Saved “{saved}” to the Knowledge Base as a draft.</p>}
      <ErrorNote error={error ?? saveError} />
      <p className="text-xs text-muted">
        Built only from NEXUS records: goals, approvals, KPI values, deal stage changes and automation runs. It contains no
        model-written text, so nothing in it is estimated.
      </p>
      {data ? <Card><Prose text={data.markdown} /></Card> : !error && <p className="text-sm text-muted">Loading…</p>}
    </div>
  );
}

// ----------------------------------------------------------------- profile

function Profile() {
  const { can } = useSession();
  const [p, setP] = useState<BusinessProfile | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => { businessApi.overview().then((o) => setP(o.profile)).catch(setError); }, []);
  if (error && !p) return <ErrorNote error={error} />;
  if (!p) return <p className="text-sm text-muted">Loading…</p>;
  const manage = can("business:manage");
  const area = (k: keyof BusinessProfile, label: string, hint: string) => (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={`bp-${k}`} className="text-sm text-muted">{label}</label>
      <textarea id={`bp-${k}`} rows={3} disabled={!manage} value={String(p[k] ?? "")} placeholder={hint}
        onChange={(e) => { setP({ ...p, [k]: e.target.value }); setSaved(false); }}
        className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm text-fg focus:border-primary focus:outline-none disabled:opacity-70" />
    </div>
  );
  return (
    <form className="flex max-w-3xl flex-col gap-4" onSubmit={async (e) => {
      e.preventDefault();
      try {
        setP(await businessApi.saveProfile({ business_name: p.business_name, description: p.description, customers: p.customers,
          offerings: p.offerings, operating_cadence: p.operating_cadence, currency: p.currency.toUpperCase() }));
        setSaved(true);
        setError(null);
      } catch (err) {
        setError(err);
      }
    }}>
      <p className="text-sm text-muted">
        Agents read this (with the KPIs and pipeline) through the read-only business_snapshot tool, so plans and drafts fit the
        business. Don&apos;t put passwords or keys here; they are refused.
      </p>
      <div className="grid gap-3 sm:grid-cols-[1fr_8rem]">
        <Field id="bp-name" label="Business name" value={p.business_name} disabled={!manage} maxLength={200}
          onChange={(e) => { setP({ ...p, business_name: e.target.value }); setSaved(false); }} />
        <Field id="bp-currency" label="Main currency" value={p.currency} disabled={!manage} maxLength={3}
          onChange={(e) => { setP({ ...p, currency: e.target.value }); setSaved(false); }} />
      </div>
      {area("description", "What the business does", "e.g. A bakery supplying sourdough to cafés in Berlin")}
      {area("customers", "Who the customers are", "Segments, typical buyers, regions")}
      {area("offerings", "Products and services", "What you sell and how it's priced")}
      {area("operating_cadence", "Operating rhythm", "e.g. Weekly review Monday 9:00; monthly board update")}
      <ErrorNote error={error} />
      {saved && <p role="status" className="text-sm text-success">Saved.</p>}
      {manage ? <Button type="submit" className="self-start">Save profile</Button>
        : <p className="text-xs text-muted">Only owners and operators can edit the profile.</p>}
    </form>
  );
}

// ----------------------------------------------------------------- page

export default function BusinessView() {
  const [tab, setTab] = useState<Tab>("overview");
  return (
    <div className="flex flex-col gap-6">
      <header>
        <h1 className="text-2xl font-semibold">Business Operations</h1>
        <p className="mt-1 max-w-3xl text-sm text-muted">
          Your business profile, the KPIs you track, the sales pipeline and a weekly operating report built from what actually
          happened. Agents can read this to plan and draft. They never change it, and nothing here is estimated by a model.
        </p>
      </header>
      <div role="tablist" aria-label="Business Operations sections" className="flex flex-wrap gap-1 border-b border-line">
        {TABS.map((t) => (
          <button key={t.key} role="tab" id={`tab-${t.key}`} aria-selected={tab === t.key} aria-controls={`panel-${t.key}`}
            onClick={() => setTab(t.key)}
            className={cx("-mb-px border-b-2 px-3 py-2 text-sm", tab === t.key ? "border-primary text-fg" : "border-transparent text-muted hover:text-fg")}>
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "overview" && <Overview go={setTab} />}
        {tab === "pipeline" && <Pipeline />}
        {tab === "kpis" && <Kpis />}
        {tab === "report" && <Report />}
        {tab === "profile" && <Profile />}
      </div>
    </div>
  );
}
