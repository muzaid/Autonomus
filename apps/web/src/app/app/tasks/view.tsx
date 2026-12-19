"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Card, ErrorNote, formatTime } from "@/components/ui";
import { AGENT_LABELS, WorkStatus } from "@/components/work-ui";
import { work, type Task } from "@/lib/api";
import { useLiveEvents } from "@/lib/realtime";

const FILTERS: [string, string][] = [
  ["", "All"],
  ["queued,planned,running,retrying,planning", "Active"],
  ["failed,blocked", "Needs attention"],
  ["completed,verified", "Done"],
  ["cancelled", "Cancelled"],
];

export default function TasksPage() {
  const [status, setStatus] = useState("");
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(
    () =>
      work
        .tasks(`?limit=200${status ? `&status=${status}` : ""}`)
        .then((p) => {
          setTasks(p.items);
          setTotal(p.total);
        })
        .catch(setError),
    [status],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useLiveEvents(useCallback((e) => e.type === "task_event" && void load(), [load]));

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold">Task Manager</h1>
        <p className="text-muted">Every task, its agent and its state. Open a goal for the full timeline and controls.</p>
      </div>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Filter tasks">
        {FILTERS.map(([v, label]) => (
          <button
            key={label}
            aria-pressed={status === v}
            onClick={() => setStatus(v)}
            className={`rounded-full border px-3 py-1 text-sm ${status === v ? "border-primary bg-primary/15 text-primary" : "border-line text-muted hover:bg-surface-2"}`}
          >
            {label}
          </button>
        ))}
      </div>
      <ErrorNote error={error} />
      <Card>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Tasks</caption>
            <thead className="text-xs text-muted uppercase">
              <tr>
                <th scope="col" className="py-2 pr-4">Task</th>
                <th scope="col" className="py-2 pr-4">Agent</th>
                <th scope="col" className="py-2 pr-4">Status</th>
                <th scope="col" className="py-2 pr-4">Attempts</th>
                <th scope="col" className="py-2">Updated</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {tasks?.map((t) => (
                <tr key={t.id}>
                  <td className="py-2 pr-4">
                    {t.goal_id ? <Link href={`/app/projects/${t.goal_id}`} className="text-primary hover:underline">{t.title}</Link> : t.title}
                    {t.error && <span className="block text-xs text-danger">{t.error.slice(0, 140)}</span>}
                  </td>
                  <td className="py-2 pr-4">{AGENT_LABELS[t.agent_name ?? ""] ?? t.agent_name}</td>
                  <td className="py-2 pr-4"><WorkStatus status={t.status} /></td>
                  <td className="py-2 pr-4">{t.attempts}/{t.max_attempts}</td>
                  <td className="py-2 text-xs text-muted">{formatTime(t.updated_at)}</td>
                </tr>
              ))}
              {tasks?.length === 0 && (
                <tr><td colSpan={5} className="py-6 text-center text-muted">No tasks.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-sm text-muted">{total} tasks</p>
      </Card>
    </div>
  );
}
