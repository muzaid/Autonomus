"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, cx, formatTime } from "@/components/ui";
import { WorkStatus } from "@/components/work-ui";
import { automationsApi, type Automation, type AutomationInput } from "@/lib/api";
import { WEEKDAYS, browserTimeZone, draftFromSchedule, scheduleFromDraft, type ScheduleDraft } from "@/lib/automations";

const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

function ScheduleEditor({ draft, onChange }: { draft: ScheduleDraft; onChange: (d: ScheduleDraft) => void }) {
  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="mb-1 text-xs text-muted uppercase">When it runs</legend>
      <div className="flex flex-wrap gap-4 text-sm">
        {(["weekly", "daily", "interval"] as const).map((k) => (
          <label key={k} className="flex items-center gap-2">
            <input type="radio" name="schedule-kind" checked={draft.kind === k} onChange={() => onChange({ ...draft, kind: k })} />
            {k === "weekly" ? "On chosen days" : k === "daily" ? "Every day" : "Every few hours"}
          </label>
        ))}
      </div>
      {draft.kind === "interval" ? (
        <Field id="every-hours" label="Every (hours)" inputMode="decimal" value={draft.everyHours}
          hint="At least 0.25 (15 minutes), at most 168 (a week)"
          onChange={(e) => onChange({ ...draft, everyHours: e.target.value })} />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field id="run-time" label="Time (24-hour)" type="time" value={draft.time}
            onChange={(e) => onChange({ ...draft, time: e.target.value })} />
          <Field id="run-tz" label="Time zone" value={draft.timezone} hint="IANA name, e.g. Europe/Berlin"
            onChange={(e) => onChange({ ...draft, timezone: e.target.value })} />
        </div>
      )}
      {draft.kind === "weekly" && (
        <div className="flex flex-wrap gap-3 text-sm" role="group" aria-label="Days">
          {WEEKDAYS.map((d, i) => (
            <label key={d} className="flex items-center gap-1.5">
              <input type="checkbox" checked={draft.days.includes(i)}
                onChange={(e) => onChange({ ...draft, days: e.target.checked ? [...draft.days, i] : draft.days.filter((x) => x !== i) })} />
              {d}
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

function AutomationForm({ initial, submitLabel, onSubmit, onCancel }: {
  initial?: Automation; submitLabel: string; onSubmit: (b: AutomationInput) => Promise<void>; onCancel?: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [objective, setObjective] = useState(initial?.objective ?? "");
  const [criteria, setCriteria] = useState((initial?.success_criteria ?? []).join("\n"));
  const [review, setReview] = useState(initial?.require_plan_review ?? true);
  const [draft, setDraft] = useState<ScheduleDraft>(() => draftFromSchedule(initial?.schedule));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  return (
    <form className="flex flex-col gap-4" onSubmit={async (e) => {
      e.preventDefault();
      const schedule = scheduleFromDraft(draft);
      if (typeof schedule === "string") return setError(new Error(schedule));
      setBusy(true);
      setError(null);
      try {
        await onSubmit({ name: name.trim(), objective: objective.trim(), success_criteria: lines(criteria),
          constraints: initial?.constraints ?? [], require_plan_review: review, schedule });
      } catch (err) {
        setError(err);
      } finally {
        setBusy(false);
      }
    }}>
      <Field id="auto-name" label="Name" value={name} maxLength={200} placeholder="e.g. Monday competitor scan"
        onChange={(e) => setName(e.target.value)} />
      <div className="flex flex-col gap-1.5">
        <label htmlFor="auto-objective" className="text-sm text-muted">What should NEXUS do each time?</label>
        <textarea id="auto-objective" rows={3} value={objective} onChange={(e) => setObjective(e.target.value)}
          className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg focus:border-primary focus:outline-none" />
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="auto-criteria" className="text-sm text-muted">Success criteria (optional, one per line)</label>
        <textarea id="auto-criteria" rows={2} value={criteria} onChange={(e) => setCriteria(e.target.value)}
          className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg focus:border-primary focus:outline-none" />
      </div>
      <ScheduleEditor draft={draft} onChange={setDraft} />
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-1" checked={review} onChange={(e) => setReview(e.target.checked)} />
        <span>Wait for me to review each plan before agents start
          <span className="block text-xs text-muted">Recommended. Without it, each run starts as soon as it is planned. Sensitive actions always need approval either way.</span></span>
      </label>
      <ErrorNote error={error} />
      <div className="flex gap-2">
        <Button type="submit" disabled={busy || !name.trim() || !objective.trim()}>{submitLabel}</Button>
        {onCancel && <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>}
      </div>
    </form>
  );
}

function AutomationCard({ a, onChanged }: { a: Automation; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [detail, setDetail] = useState<Automation | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const loadRuns = useCallback(() => automationsApi.get(a.id).then(setDetail).catch(setError), [a.id]);
  useEffect(() => { if (open) void loadRuns(); }, [open, loadRuns, a.run_count]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      onChanged();
      if (open) await loadRuns();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <article aria-labelledby={`auto-${a.id}`} className="flex flex-col gap-3">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 id={`auto-${a.id}`} className="font-semibold">{a.name}</h3>
            <p className="mt-1 text-sm text-muted">{a.schedule_text} · runs as {a.owner.display_name ?? "its creator"}</p>
          </div>
          <WorkStatus status={a.enabled ? "active" : "paused"} />
        </header>
        <p className="text-sm whitespace-pre-wrap">{a.objective}</p>
        <dl className="grid gap-2 text-sm sm:grid-cols-3">
          <div><dt className="text-xs text-muted uppercase">Next run</dt><dd>{a.enabled ? formatTime(a.next_run_at) : "—"}</dd></div>
          <div><dt className="text-xs text-muted uppercase">Last run</dt><dd>{formatTime(a.last_run_at)}</dd></div>
          <div><dt className="text-xs text-muted uppercase">Goals started</dt><dd>{a.run_count}</dd></div>
        </dl>
        {a.paused_reason && <p className="text-sm text-warning">{a.paused_reason}</p>}
        <ErrorNote error={error} />
        {notice && (
          <p role="status" className={cx("rounded-ctl border px-3 py-2 text-sm", notice.ok ? "border-success/40 bg-success/10 text-success" : "border-warning/40 bg-warning/10 text-warning")}>
            {notice.text}
          </p>
        )}
        {editing ? (
          <AutomationForm initial={a} submitLabel="Save changes" onCancel={() => setEditing(false)}
            onSubmit={async (b) => { await automationsApi.update(a.id, b); setEditing(false); onChanged(); }} />
        ) : (
          <div className="flex flex-wrap gap-2 border-t border-line pt-3">
            {a.can_edit && (
              <Button disabled={busy} onClick={() => act(async () => {
                const r = await automationsApi.run(a.id);
                setNotice(r.run.status === "started"
                  ? { ok: true, text: "Started a goal. Open it from the run history below." }
                  : { ok: false, text: `Not started: ${r.run.detail ?? r.run.status}` });
                setOpen(true);
              })}>Run now</Button>
            )}
            {a.can_edit && <Button variant="ghost" onClick={() => setEditing(true)}>Edit</Button>}
            {a.enabled && a.can_pause && <Button variant="ghost" disabled={busy} onClick={() => act(() => automationsApi.pause(a.id))}>Pause</Button>}
            {!a.enabled && a.can_edit && <Button variant="ghost" disabled={busy} onClick={() => act(() => automationsApi.resume(a.id))}>Resume</Button>}
            <Button variant="ghost" onClick={() => setOpen((o) => !o)} aria-expanded={open}>{open ? "Hide runs" : "Run history"}</Button>
            {a.can_pause && (confirmDelete ? (
              <span className="inline-flex gap-2">
                <Button variant="danger" disabled={busy} onClick={() => act(() => automationsApi.remove(a.id))}>Delete automation</Button>
                <Button variant="ghost" onClick={() => setConfirmDelete(false)}>Keep</Button>
              </span>
            ) : <Button variant="danger" onClick={() => setConfirmDelete(true)}>Delete</Button>)}
          </div>
        )}
        {!a.can_edit && <p className="text-xs text-muted">Only its creator can change it or run it now, because it runs with their permissions.</p>}
        {open && (
          <div className="overflow-x-auto">
            {!detail?.runs?.length ? <p className="text-sm text-muted">No runs yet.</p> : (
              <table className="w-full min-w-[520px] text-left text-sm">
                <caption className="sr-only">Run history for {a.name}</caption>
                <thead className="text-xs text-muted uppercase">
                  <tr><th className="py-2 pr-3">When</th><th className="pr-3">Trigger</th><th className="pr-3">Result</th><th>Detail</th></tr>
                </thead>
                <tbody>
                  {detail.runs.map((r) => (
                    <tr key={r.id} className="border-t border-line align-top">
                      <td className="py-2 pr-3 whitespace-nowrap text-muted">{formatTime(r.created_at)}</td>
                      <td className="pr-3">{r.trigger === "schedule" ? "Schedule" : "Run now"}</td>
                      <td className="pr-3"><WorkStatus status={r.status} /></td>
                      <td className="text-xs">
                        {r.goal_id ? <Link className="text-primary underline" href={`/app/projects/${r.goal_id}`}>Open goal</Link> : <span className="text-muted">{r.detail}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
      </article>
    </Card>
  );
}

export default function AutomationsView() {
  const { can } = useSession();
  const [items, setItems] = useState<Automation[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [creating, setCreating] = useState(false);

  const load = useCallback(() => {
    automationsApi.list().then((x) => { setItems(x); setError(null); }).catch(setError);
  }, []);
  useEffect(() => {
    load();
    const id = setInterval(load, 30_000); // next/last run times change on the server's schedule
    return () => clearInterval(id);
  }, [load]);

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Automations</h1>
          <p className="mt-1 max-w-3xl text-sm text-muted">
            Goals that start on a schedule. Each run is a normal goal with your permissions: it is planned, can wait for your
            plan review, and any sensitive action still needs approval. A run is skipped while the previous one is still in
            progress or the emergency stop is on. Times use the time zone you choose ({browserTimeZone()} here).
          </p>
        </div>
        {can("goals:write") && !creating && <Button onClick={() => setCreating(true)}>New automation</Button>}
      </header>
      {creating && (
        <Card title="New automation">
          <AutomationForm submitLabel="Create automation" onCancel={() => setCreating(false)}
            onSubmit={async (b) => { await automationsApi.create(b); setCreating(false); load(); }} />
        </Card>
      )}
      <ErrorNote error={error} />
      {items === null && !error && <p className="text-sm text-muted">Loading…</p>}
      {items?.length === 0 && !creating && <Card><p className="text-sm text-muted">No automations yet.</p></Card>}
      <div className="grid gap-4 xl:grid-cols-2">
        {items?.map((a) => <AutomationCard key={a.id} a={a} onChanged={load} />)}
      </div>
    </div>
  );
}
