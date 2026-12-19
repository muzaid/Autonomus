"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, formatTime } from "@/components/ui";
import { Progress, WorkStatus } from "@/components/work-ui";
import { work, type Goal } from "@/lib/api";
import { useLiveEvents } from "@/lib/realtime";

const lines = (s: string) => s.split("\n").map((l) => l.trim()).filter(Boolean);

export default function ProjectsPage() {
  const { can } = useSession();
  const router = useRouter();
  const [goals, setGoals] = useState<Goal[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => work.goals().then((p) => setGoals(p.items)).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);
  useLiveEvents(useCallback((e) => e.type === "task_event" && void load(), [load]));

  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    setBusy(true);
    try {
      const g = await work.createGoal({
        title: String(f.get("title")),
        objective: String(f.get("objective")),
        success_criteria: lines(String(f.get("criteria") ?? "")),
        constraints: lines(String(f.get("constraints") ?? "")),
        require_plan_review: f.get("review") === "on",
      });
      router.push(`/app/projects/${g.id}`);
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Goals &amp; Projects</h1>
        <p className="text-muted">Describe an outcome. The orchestrator plans it, specialists execute, you stay in control.</p>
      </div>
      <ErrorNote error={error} />
      {can("goals:write") && (
        <Card title="New goal">
          <form onSubmit={create} className="grid gap-4 md:grid-cols-2">
            <Field label="Title" id="title" name="title" required maxLength={300} placeholder="Launch plan for the spring campaign" />
            <div className="flex flex-col gap-1.5 md:row-span-2">
              <label htmlFor="objective" className="text-sm text-muted">Objective</label>
              <textarea id="objective" name="objective" required maxLength={20000} rows={5}
                className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm focus:border-primary focus:outline-none"
                placeholder="What outcome do you want, for whom, and by when?" />
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="criteria" className="text-sm text-muted">Success criteria (one per line)</label>
              <textarea id="criteria" name="criteria" rows={2} className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" />
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="constraints" className="text-sm text-muted">Constraints (one per line)</label>
              <textarea id="constraints" name="constraints" rows={2} className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" />
            </div>
            <div className="flex items-end justify-between gap-3">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" name="review" defaultChecked aria-label="Review the plan before agents start" className="h-4 w-4 accent-[var(--primary)]" />
                Let me review the plan before agents start
              </label>
              <Button type="submit" disabled={busy}>{busy ? "Creating…" : "Create goal"}</Button>
            </div>
          </form>
        </Card>
      )}
      <Card title="Goals">
        {!goals ? (
          <p className="text-sm text-muted">Loading…</p>
        ) : goals.length === 0 ? (
          <p className="text-sm text-muted">No goals yet.</p>
        ) : (
          <ul className="divide-y divide-line">
            {goals.map((g) => (
              <li key={g.id} className="py-3">
                <Link href={`/app/projects/${g.id}`} className="grid gap-2 rounded-ctl p-2 hover:bg-surface-2 md:grid-cols-[1fr_auto_12rem] md:items-center">
                  <div className="min-w-0">
                    <p className="truncate font-medium">{g.title}</p>
                    <p className="truncate text-xs text-muted">{g.status_reason ?? `Created ${formatTime(g.created_at)}`}</p>
                  </div>
                  <WorkStatus status={g.status} />
                  <Progress percent={g.progress.percent} label={`${g.title} progress`} />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
