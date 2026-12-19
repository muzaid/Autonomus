"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, formatTime } from "@/components/ui";
import { AGENT_LABELS, Progress, Prose, WorkStatus } from "@/components/work-ui";
import { work, type GoalDetail, type Task, type TaskDetail } from "@/lib/api";
import { useLiveEvents, type ConnState } from "@/lib/realtime";

function LiveBadge({ state }: { state: ConnState }) {
  return (
    <span className="text-xs text-muted" role="status">
      {state === "open" ? "● Live" : state === "reconnecting" ? "Reconnecting…" : "Connecting…"}
    </span>
  );
}

function TaskRow({ task, steps, onAction }: { task: Task; steps: Task[]; onAction: () => void }) {
  const { can } = useSession();
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const deps = task.depends_on.map((id) => steps.find((s) => s.id === id)?.title).filter(Boolean);

  useEffect(() => {
    if (open) work.task(task.id).then(setDetail).catch(setError);
  }, [open, task.id, task.status]);

  async function act(action: "retry" | "cancel") {
    try {
      await work.taskAction(task.id, action);
      onAction();
    } catch (err) {
      setError(err);
    }
  }

  const out = task.output as { summary?: string; result?: string; open_questions?: string[] } | null;
  return (
    <li className="rounded-ctl border border-line bg-surface-2/40">
      <button
        className="flex w-full flex-wrap items-center gap-3 p-3 text-left"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="w-8 font-mono text-xs text-muted">{task.step_key ?? task.kind}</span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{task.title}</span>
          <span className="block text-xs text-muted">
            {AGENT_LABELS[task.agent_name ?? ""] ?? task.agent_name}
            {deps.length > 0 && ` · after ${deps.join(", ")}`}
            {task.attempts > 1 && ` · attempt ${task.attempts}/${task.max_attempts}`}
          </span>
        </span>
        <WorkStatus status={task.status} />
      </button>
      {open && (
        <div className="flex flex-col gap-3 border-t border-line p-3">
          <ErrorNote error={error} />
          {typeof task.input.instructions === "string" && (
            <div>
              <p className="text-xs text-muted uppercase">Instructions</p>
              <Prose text={task.input.instructions} />
            </div>
          )}
          {task.error && <p className="text-sm text-danger">Error: {task.error}</p>}
          {task.status === "awaiting_approval" && (
            <p className="text-sm text-warning">
              This step is waiting for a human decision. <Link href="/app/approvals" className="underline">Open the Approval Center</Link>
            </p>
          )}
          {out?.result && (
            <div>
              <p className="text-xs text-muted uppercase">Output</p>
              {out.summary && <p className="mb-1 text-sm font-medium">{out.summary}</p>}
              <Prose text={out.result} />
              {out.open_questions && out.open_questions.length > 0 && (
                <p className="mt-2 text-xs text-warning">Open questions: {out.open_questions.join("; ")}</p>
              )}
            </div>
          )}
          {detail && (
            <div>
              <p className="text-xs text-muted uppercase">Timeline</p>
              <ol className="mt-1 flex flex-col gap-1 border-l border-line pl-3 text-xs">
                {detail.events.map((e) => (
                  <li key={e.id}>
                    <time className="text-muted" dateTime={e.created_at}>{formatTime(e.created_at)}</time>{" "}
                    <span className="font-mono">{e.event_type}</span>
                    {e.to_status && <> → {e.to_status}</>} <span className="text-muted">by {e.actor_type}{e.actor_id ? `:${e.actor_id.slice(0, 18)}` : ""}</span>
                    {typeof e.payload.error === "string" && <span className="text-danger"> — {e.payload.error}</span>}
                  </li>
                ))}
              </ol>
              {detail.tool_calls.length > 0 && (
                <div className="mt-2">
                  <p className="text-xs text-muted uppercase">Tool calls</p>
                  <ul className="mt-1 flex flex-col gap-1 text-xs">
                    {detail.tool_calls.map((c) => (
                      <li key={c.id} className="rounded-ctl border border-line p-2">
                        <span className="font-mono">{c.tool_name}</span> <WorkStatus status={c.status} />{" "}
                        <span className="text-muted">policy: {c.policy_decision.decision} ({c.policy_decision.risk_tier ?? "?"})</span>
                        {c.policy_decision.reasons && c.policy_decision.decision === "deny" && (
                          <span className="block text-danger">{c.policy_decision.reasons.join("; ")}</span>
                        )}
                        {c.error && c.policy_decision.decision !== "deny" && <span className="block text-danger">{c.error}</span>}
                        <code className="block truncate text-muted">{JSON.stringify(c.args)}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {detail.executions.map((x) => (
                <p key={x.id} className="mt-1 text-xs text-muted">
                  Execution {x.status} · {x.model ?? "no model"} · {x.input_tokens}/{x.output_tokens} tokens
                </p>
              ))}
            </div>
          )}
          {can("tasks:write") && (
            <div className="flex gap-2">
              {["failed", "blocked"].includes(task.status) && <Button variant="ghost" onClick={() => act("retry")}>Retry</Button>}
              {["queued", "planned", "running", "retrying", "blocked", "failed"].includes(task.status) && (
                <Button variant="danger" onClick={() => act("cancel")}>Cancel task</Button>
              )}
            </div>
          )}
        </div>
      )}
    </li>
  );
}

function Clarify({ goal, onDone }: { goal: GoalDetail; onDone: () => void }) {
  const [error, setError] = useState<unknown>(null);
  const qs = goal.plan?.clarifications_needed ?? [];
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    try {
      await work.clarify(goal.id, qs.map((q, i) => ({ question: q, answer: String(f.get(`a${i}`)) })));
      onDone();
    } catch (err) {
      setError(err);
    }
  }
  return (
    <Card title="The orchestrator needs more information">
      <form onSubmit={submit} className="flex flex-col gap-3">
        {qs.map((q, i) => (
          <div key={i} className="flex flex-col gap-1.5">
            <label htmlFor={`a${i}`} className="text-sm">{q}</label>
            <textarea id={`a${i}`} name={`a${i}`} required rows={2} className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" />
          </div>
        ))}
        <ErrorNote error={error} />
        <Button type="submit" className="self-start">Send answers and re-plan</Button>
      </form>
    </Card>
  );
}

export function GoalView({ id }: { id: string }) {
  const { can } = useSession();
  const [goal, setGoal] = useState<GoalDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(() => work.goal(id).then(setGoal).catch(setError), [id]);
  useEffect(() => {
    void load();
  }, [load]);
  const live = useLiveEvents(useCallback((e) => e.type === "task_event" && e.goal_id === id && void load(), [id, load]));

  async function act(action: "start" | "pause" | "resume" | "cancel") {
    try {
      setGoal(await work.goalAction(id, action));
    } catch (err) {
      setError(err);
    }
  }

  if (!goal) return error ? <ErrorNote error={error} /> : <p className="text-muted">Loading goal…</p>;
  const steps = goal.tasks.filter((t) => t.kind === "execute");
  const planTasks = goal.tasks.filter((t) => t.kind !== "execute");
  const write = can("goals:write");

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <Link href="/app/projects" className="text-sm text-primary hover:underline">← Goals</Link>
          <h1 className="mt-1 text-2xl font-semibold">{goal.title}</h1>
          <div className="mt-1 flex flex-wrap items-center gap-3">
            <WorkStatus status={goal.status} />
            <LiveBadge state={live} />
            {goal.status_reason && <span className="text-sm text-muted">{goal.status_reason}</span>}
          </div>
        </div>
        {write && (
          <div className="flex flex-wrap gap-2">
            {goal.status === "planned" && <Button onClick={() => act("start")}>Approve plan &amp; start</Button>}
            {["running", "planning", "planned"].includes(goal.status) && <Button variant="ghost" onClick={() => act("pause")}>Pause</Button>}
            {goal.status === "paused" && <Button variant="ghost" onClick={() => act("resume")}>Resume</Button>}
            {!["completed", "verified", "cancelled"].includes(goal.status) && <Button variant="danger" onClick={() => act("cancel")}>Cancel goal</Button>}
          </div>
        )}
      </div>
      <ErrorNote error={error} />

      <Card title="Objective">
        <Prose text={goal.objective} />
        {goal.success_criteria.length > 0 && (
          <ul className="mt-3 list-disc pl-5 text-sm text-muted">
            {goal.success_criteria.map((c) => <li key={c}>{c}</li>)}
          </ul>
        )}
        {steps.length > 0 && <div className="mt-4"><Progress percent={goal.progress.percent} label="Goal progress" /></div>}
      </Card>

      {goal.status === "blocked" && write && <Clarify goal={goal} onDone={load} />}

      {goal.plan?.understanding && (
        <Card title="Execution plan">
          <p className="mb-3 text-sm text-muted">{goal.plan.understanding}</p>
          {steps.length === 0 ? (
            <p className="text-sm text-muted">No steps yet.</p>
          ) : (
            <ol className="flex flex-col gap-2">
              {steps.map((t) => <TaskRow key={t.id} task={t} steps={steps} onAction={load} />)}
            </ol>
          )}
        </Card>
      )}

      {goal.final_report && (
        <Card title="Final report">
          <p className="mb-2 font-medium">{goal.final_report.summary}</p>
          <Prose text={goal.final_report.report} />
          <h3 className="mt-4 text-sm font-semibold">Success criteria</h3>
          <ul className="mt-1 flex flex-col gap-1 text-sm">
            {goal.final_report.criteria.map((c) => (
              <li key={c.criterion}>
                <span className={c.met ? "text-success" : "text-warning"}>{c.met ? "Met" : "Not met"}</span> — {c.criterion}
                <span className="block text-xs text-muted">{c.evidence}</span>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-muted">
            {goal.status === "verified"
              ? "Verified by the Auditor agent against step outputs and recorded tool results."
              : "Not verified yet: see the Auditor task below."}
          </p>
          {goal.final_report.next_steps.length > 0 && (
            <>
              <h3 className="mt-4 text-sm font-semibold">Next steps</h3>
              <ul className="list-disc pl-5 text-sm">{goal.final_report.next_steps.map((s) => <li key={s}>{s}</li>)}</ul>
            </>
          )}
        </Card>
      )}

      <Card title="Orchestrator tasks">
        <ol className="flex flex-col gap-2">
          {planTasks.map((t) => <TaskRow key={t.id} task={t} steps={steps} onAction={load} />)}
        </ol>
      </Card>
    </div>
  );
}
