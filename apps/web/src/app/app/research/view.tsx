"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, formatTime } from "@/components/ui";
import { WorkStatus } from "@/components/work-ui";
import { knowledge, work, type Source, type Task } from "@/lib/api";
import { useLiveEvents } from "@/lib/realtime";

export default function ResearchView() {
  const { can } = useSession();
  const router = useRouter();
  const [sources, setSources] = useState<Source[] | null>(null);
  const [reports, setReports] = useState<Task[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    knowledge.sources().then((r) => setSources(r.sources)).catch(setError);
    work.tasks("?agent=research&limit=50").then((p) => setReports(p.items)).catch(setError);
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  useLiveEvents(useCallback((e) => e.type === "task_event" && e.agent === "research" && load(), [load]));

  async function start(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const question = String(f.get("question")).trim();
    const urls = String(f.get("urls") ?? "").split(/\s+/).filter((u) => /^https?:\/\//.test(u));
    setBusy(true);
    try {
      const g = await work.createGoal({
        title: `Research: ${question.slice(0, 110)}`,
        objective: question + (urls.length ? `\n\nStart from these sources:\n${urls.join("\n")}` : ""),
        constraints: ["Assign the investigation to the Research agent", "Cite only pages that were actually fetched; label everything else as unverified"],
        require_plan_review: f.get("review") === "on",
      });
      router.push(`/app/projects/${g.id}`);
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5">
      <div>
        <h1 className="text-2xl font-semibold">Research</h1>
        <p className="text-muted">Source-backed research. Agents read only public pages, and every fetch is listed below.</p>
      </div>
      <ErrorNote error={error} />
      {can("goals:write") && (
        <Card title="New research question">
          <form onSubmit={start} className="flex flex-col gap-3">
            <label htmlFor="question" className="text-sm text-muted">Question</label>
            <textarea id="question" name="question" required maxLength={5000} rows={3}
              className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" placeholder="What do you want to find out?" />
            <label htmlFor="urls" className="text-sm text-muted">Starting URLs (optional, one per line — there is no search engine yet)</label>
            <textarea id="urls" name="urls" rows={2} className="rounded-ctl border border-line bg-canvas px-3 py-2 font-mono text-xs" />
            <div className="flex items-center justify-between gap-3">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" name="review" aria-label="Review the plan first" /> Review the plan first
              </label>
              <Button type="submit" disabled={busy}>{busy ? "Starting…" : "Start research"}</Button>
            </div>
          </form>
        </Card>
      )}

      <Card title="Sources fetched by agents">
        {!sources ? <p className="text-sm text-muted">Loading…</p> : sources.length === 0 ? (
          <p className="text-sm text-muted">No pages fetched yet.</p>
        ) : (
          <ul className="divide-y divide-line text-sm">
            {sources.map((s) => (
              <li key={s.id} className="py-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <a href={s.final_url ?? s.url} target="_blank" rel="noopener noreferrer nofollow" className="truncate text-primary hover:underline">
                    {s.title || s.url}
                  </a>
                  <WorkStatus status={s.status} />
                </div>
                <p className="truncate font-mono text-xs text-muted">{s.url}{s.http_status ? ` · HTTP ${s.http_status}` : ""}</p>
                {s.excerpt && <p className="mt-1 text-xs text-muted">{s.excerpt}…</p>}
                {s.error && <p className="mt-1 text-xs text-danger">{s.error}</p>}
                <p className="mt-1 text-xs text-muted">
                  {formatTime(s.fetched_at)}{s.goal_id && <> · for <Link href={`/app/projects/${s.goal_id}`} className="text-primary hover:underline">{s.goal_title}</Link></>}
                </p>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title="Research reports">
        {!reports ? <p className="text-sm text-muted">Loading…</p> : reports.length === 0 ? (
          <p className="text-sm text-muted">No research steps yet.</p>
        ) : (
          <ul className="divide-y divide-line text-sm">
            {reports.map((t) => {
              const out = t.output as { summary?: string; confidence?: string } | null;
              return (
                <li key={t.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
                  <div className="min-w-0">
                    {t.goal_id ? <Link href={`/app/projects/${t.goal_id}`} className="text-primary hover:underline">{t.title}</Link> : t.title}
                    {out?.summary && <p className="text-xs text-muted">{out.summary}{out.confidence ? ` · confidence ${out.confidence}` : ""}</p>}
                  </div>
                  <WorkStatus status={t.status} />
                </li>
              );
            })}
          </ul>
        )}
      </Card>
    </div>
  );
}
