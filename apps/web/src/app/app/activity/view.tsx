"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, StatusBadge, formatTime } from "@/components/ui";
import { nexus, type AuditEvent } from "@/lib/api";

const PAGE = 50;

export default function ActivityPage() {
  const { can } = useSession();
  const [items, setItems] = useState<AuditEvent[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState("");
  const [outcome, setOutcome] = useState("");
  const [error, setError] = useState<unknown>(null);

  // Filters are applied on submit; `query` is the committed filter state that drives fetching.
  const [query, setQuery] = useState({ action: "", outcome: "", n: 0 });
  const allowed = can("audit:read");

  useEffect(() => {
    if (!allowed) return;
    const q = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
    if (query.action) q.set("action", query.action);
    if (query.outcome) q.set("outcome", query.outcome);
    nexus.audit(`?${q}`).then(
      (page) => {
        setItems(page.items);
        setTotal(page.total);
        setError(null);
      },
      setError,
    );
  }, [allowed, offset, query]);

  if (!can("audit:read"))
    return <p className="text-muted">Your role does not include permission to read the audit trail.</p>;

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold">Activity Logs</h1>
        <p className="text-muted">Append-only audit trail for this workspace.</p>
      </div>
      <Card>
        <form
          className="mb-4 flex flex-wrap items-end gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            setOffset(0);
            setQuery((q) => ({ action, outcome, n: q.n + 1 }));
          }}
        >
          <label className="flex flex-col gap-1 text-sm text-muted">
            Action prefix
            <input
              value={action}
              onChange={(e) => setAction(e.target.value)}
              placeholder="e.g. auth."
              className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg"
            />
          </label>
          <label className="flex flex-col gap-1 text-sm text-muted">
            Outcome
            <select
              value={outcome}
              onChange={(e) => setOutcome(e.target.value)}
              className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg"
            >
              <option value="">All</option>
              <option value="success">Success</option>
              <option value="failure">Failure</option>
              <option value="denied">Denied</option>
            </select>
          </label>
          <Button type="submit" variant="ghost">
            Apply
          </Button>
        </form>
        <ErrorNote error={error} />
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Audit events</caption>
            <thead className="text-xs text-muted uppercase">
              <tr>
                <th scope="col" className="py-2 pr-4">Time</th>
                <th scope="col" className="py-2 pr-4">Action</th>
                <th scope="col" className="py-2 pr-4">Outcome</th>
                <th scope="col" className="py-2 pr-4">Actor</th>
                <th scope="col" className="py-2 pr-4">Resource</th>
                <th scope="col" className="py-2">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {items.map((e) => (
                <tr key={e.id} className="align-top">
                  <td className="py-2 pr-4 whitespace-nowrap text-muted">{formatTime(e.created_at)}</td>
                  <td className="py-2 pr-4 font-mono text-xs">{e.action}</td>
                  <td className="py-2 pr-4"><StatusBadge status={e.outcome} /></td>
                  <td className="py-2 pr-4 text-xs">
                    {e.actor_type}
                    {e.actor_id && <span className="block font-mono text-muted">{e.actor_id.slice(0, 8)}</span>}
                  </td>
                  <td className="py-2 pr-4 text-xs">{e.resource_type ?? "—"}</td>
                  <td className="py-2 font-mono text-xs text-muted">
                    {Object.keys(e.details).length ? JSON.stringify(e.details) : ""}
                  </td>
                </tr>
              ))}
              {items.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-6 text-center text-muted">No matching events.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="mt-4 flex items-center justify-between text-sm text-muted">
          <span>{total} events</span>
          <div className="flex gap-2">
            <Button variant="ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
              Previous
            </Button>
            <Button variant="ghost" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
              Next
            </Button>
          </div>
        </div>
      </Card>
    </div>
  );
}
