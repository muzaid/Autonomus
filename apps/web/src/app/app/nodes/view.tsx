"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, cx, formatTime } from "@/components/ui";
import { WorkStatus } from "@/components/work-ui";
import { nodesApi, type LocalNode, type NodeCatalog, type NodeGrant, type NodeJob, type NodeRoot } from "@/lib/api";
import { useLiveEvents } from "@/lib/realtime";

type Draft = { caps: Set<string>; roots: Map<string, boolean> }; // root name -> writable

function draftFrom(caps: string[], roots: { name: string; writable: boolean }[]): Draft {
  return { caps: new Set(caps), roots: new Map(roots.map((r) => [r.name, r.writable])) };
}

function grantOf(d: Draft): NodeGrant {
  return { capabilities: [...d.caps].sort(), roots: [...d.roots].map(([name, writable]) => ({ name, writable })) };
}

/** Checkboxes for the capabilities and folders a device offers. Grants can only narrow the offer. */
function AccessEditor({ node, catalog, draft, onChange }: {
  node: LocalNode; catalog: NodeCatalog | null; draft: Draft; onChange: (d: Draft) => void;
}) {
  const desc = (c: string) => catalog?.capabilities.find((x) => x.code === c)?.description ?? c;
  const toggleCap = (c: string) => {
    const caps = new Set(draft.caps);
    if (caps.has(c)) caps.delete(c);
    else caps.add(c);
    onChange({ ...draft, caps });
  };
  const setRoot = (r: NodeRoot, on: boolean, writable = false) => {
    const roots = new Map(draft.roots);
    if (on) roots.set(r.name, writable);
    else roots.delete(r.name);
    onChange({ ...draft, roots });
  };
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-xs text-muted uppercase">Capabilities the device offers</legend>
        {node.reported_capabilities.length === 0 && <p className="text-sm text-muted">None offered.</p>}
        {node.reported_capabilities.map((c) => (
          <label key={c} className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={draft.caps.has(c)} onChange={() => toggleCap(c)} />
            <span><span className="font-mono text-xs">{c}</span> — {desc(c)}{c === "code.run" && " (each run still needs approval)"}</span>
          </label>
        ))}
      </fieldset>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-xs text-muted uppercase">Folders the device shares</legend>
        {node.reported_paths.length === 0 && <p className="text-sm text-muted">No folders shared. Add one on the device with <code>nexus_node share</code>.</p>}
        {node.reported_paths.map((r) => {
          const on = draft.roots.has(r.name);
          return (
            <div key={r.name} className="rounded-ctl border border-line p-2 text-sm">
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-1" checked={on} onChange={(e) => setRoot(r, e.target.checked)} />
                <span className="min-w-0"><span className="font-medium">{r.name}</span><span className="block truncate font-mono text-xs text-muted" title={r.path}>{r.path}</span></span>
              </label>
              {on && r.writable && (
                <label className="mt-1 ml-6 flex items-center gap-2 text-xs text-muted">
                  <input type="checkbox" checked={draft.roots.get(r.name) ?? false} onChange={(e) => setRoot(r, true, e.target.checked)} />
                  Allow creating new files (never overwrites)
                </label>
              )}
              {!r.writable && <p className="mt-1 ml-6 text-xs text-muted">Offered read-only</p>}
            </div>
          );
        })}
      </fieldset>
    </div>
  );
}

function ConfirmButton({ label, confirmLabel, onConfirm, busy, variant = "danger" }: {
  label: string; confirmLabel: string; onConfirm: () => void; busy: boolean; variant?: "danger" | "ghost";
}) {
  const [asking, setAsking] = useState(false);
  if (!asking) return <Button variant={variant} onClick={() => setAsking(true)} disabled={busy}>{label}</Button>;
  return (
    <span className="inline-flex items-center gap-2">
      <Button variant="danger" onClick={() => { setAsking(false); onConfirm(); }} disabled={busy}>{confirmLabel}</Button>
      <Button variant="ghost" onClick={() => setAsking(false)}>Keep</Button>
    </span>
  );
}

function NodeCard({ node, catalog, onChanged }: { node: LocalNode; catalog: NodeCatalog | null; onChanged: () => void }) {
  const { can } = useSession();
  const manage = can("nodes:manage");
  const [draft, setDraft] = useState<Draft>(() =>
    node.status === "pending"
      ? draftFrom([], [])
      : draftFrom(node.capabilities, node.allowed_paths),
  );
  const [editing, setEditing] = useState(false);
  const [matched, setMatched] = useState(false);
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setPassword("");
      setEditing(false);
      onChanged();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const statusLabel = node.status === "active" ? (node.online ? "online" : "offline") : node.status;

  return (
    <Card>
      <article aria-labelledby={`node-${node.id}`} className="flex flex-col gap-4">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 id={`node-${node.id}`} className="font-semibold">{node.name}</h2>
            <p className="mt-1 text-xs text-muted">
              {node.platform ?? "Device not registered yet"}{node.agent_version && ` · agent ${node.agent_version}`} · last seen {formatTime(node.last_seen_at)}
              {node.open_jobs > 0 && ` · ${node.open_jobs} open job${node.open_jobs === 1 ? "" : "s"}`}
            </p>
            {node.status_reason && <p className="mt-1 text-xs text-warning">Reason: {node.status_reason}</p>}
          </div>
          <span className="flex items-center gap-2">
            {node.status === "active" && <WorkStatus status="active" />}
            <WorkStatus status={statusLabel} />
          </span>
        </header>

        {node.status === "pairing" && (
          <p className="text-sm text-muted">
            Waiting for the device to register with its pairing code (expires {formatTime(node.enrollment_expires_at)}).
          </p>
        )}

        {node.fingerprint && (
          <div>
            <p className="text-xs text-muted uppercase">Device fingerprint</p>
            <p className="mt-1 font-mono text-sm break-all">{node.fingerprint}</p>
          </div>
        )}

        {node.status === "pending" && manage && (
          <div className="flex flex-col gap-4 rounded-ctl border border-warning/40 bg-warning/5 p-4">
            <p className="text-sm">
              This device registered and is waiting for you. Compare the fingerprint above with the one printed on the
              device. If they differ, quarantine it instead: someone else may have used the code.
            </p>
            <label className="flex items-center gap-2 text-sm font-medium">
              <input type="checkbox" checked={matched} onChange={(e) => setMatched(e.target.checked)} />
              The fingerprint matches what the device shows
            </label>
            <AccessEditor node={node} catalog={catalog} draft={draft} onChange={setDraft} />
            <Field id={`pw-${node.id}`} label="Re-enter your password to grant access" type="password"
              autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            <ErrorNote error={error} />
            <div className="flex flex-wrap gap-2">
              <Button disabled={busy || !matched || !password}
                onClick={() => run(() => nodesApi.approve(node.id, { ...grantOf(draft), fingerprint: node.fingerprint ?? "", password }))}>
                Approve device
              </Button>
              <Button variant="danger" disabled={busy}
                onClick={() => run(() => nodesApi.action(node.id, "quarantine", { reason: "Fingerprint not confirmed" }))}>
                Quarantine
              </Button>
            </div>
          </div>
        )}

        {["active", "paused", "quarantined"].includes(node.status) && (
          <div className="flex flex-col gap-3">
            {!editing ? (
              <dl className="grid gap-3 text-sm md:grid-cols-2">
                <div>
                  <dt className="text-xs text-muted uppercase">Granted capabilities</dt>
                  <dd className="mt-1 flex flex-wrap gap-1.5">
                    {node.capabilities.length ? node.capabilities.map((c) => (
                      <span key={c} className="rounded-full bg-surface-2 px-2 py-0.5 font-mono text-xs" title={catalog?.capabilities.find((x) => x.code === c)?.description}>{c}</span>
                    )) : <span className="text-muted">Nothing</span>}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-muted uppercase">Granted folders</dt>
                  <dd className="mt-1">
                    {node.allowed_paths.length ? (
                      <ul className="flex flex-col gap-1">
                        {node.allowed_paths.map((r) => (
                          <li key={r.name}><span className="font-medium">{r.name}</span> <span className="text-xs text-muted">({r.writable ? "create files" : "read-only"})</span>
                            <span className="block truncate font-mono text-xs text-muted" title={r.path}>{r.path}</span></li>
                        ))}
                      </ul>
                    ) : <span className="text-muted">None</span>}
                  </dd>
                </div>
              </dl>
            ) : (
              <div className="flex flex-col gap-3">
                <AccessEditor node={node} catalog={catalog} draft={draft} onChange={setDraft} />
                <Field id={`pw-scope-${node.id}`} label="Password (needed only when adding access)" type="password"
                  autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
            )}

            {manage && (
              <div className="flex flex-col gap-3 border-t border-line pt-3">
                {node.status === "quarantined" && !editing && (
                  <Field id={`pw-release-${node.id}`} label="Password (needed to release from quarantine)" type="password"
                    autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
                )}
                <label className="flex flex-col gap-1 text-sm text-muted">
                  Reason (recorded in the audit log)
                  <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} aria-label="Reason"
                    className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg" />
                </label>
                <ErrorNote error={error} />
                <div className="flex flex-wrap gap-2">
                  {editing ? (
                    <>
                      <Button disabled={busy} onClick={() => run(() => nodesApi.scope(node.id, { ...grantOf(draft), password: password || undefined }))}>Save access</Button>
                      <Button variant="ghost" onClick={() => { setEditing(false); setDraft(draftFrom(node.capabilities, node.allowed_paths)); }}>Cancel</Button>
                    </>
                  ) : (
                    <>
                      {node.status !== "quarantined" && <Button variant="ghost" onClick={() => setEditing(true)}>Edit access</Button>}
                      {node.status === "active" && (
                        <Button variant="ghost" disabled={busy} onClick={() => run(() => nodesApi.action(node.id, "pause", { reason: reason || undefined }))}>Pause</Button>
                      )}
                      {node.status === "paused" && (
                        <Button variant="ghost" disabled={busy} onClick={() => run(() => nodesApi.action(node.id, "resume"))}>Resume</Button>
                      )}
                      {node.status === "quarantined" && (
                        <Button variant="ghost" disabled={busy || !password} onClick={() => run(() => nodesApi.action(node.id, "resume", { password }))}>Release from quarantine</Button>
                      )}
                      {node.status !== "quarantined" && (
                        <ConfirmButton label="Quarantine" confirmLabel="Quarantine now" busy={busy}
                          onConfirm={() => run(() => nodesApi.action(node.id, "quarantine", { reason: reason || undefined }))} />
                      )}
                    </>
                  )}
                </div>
              </div>
            )}
          </div>
        )}

        {manage && node.status !== "revoked" && (
          <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
            <ConfirmButton label={node.status === "pairing" ? "Cancel pairing" : "Revoke device"}
              confirmLabel="Revoke permanently" busy={busy}
              onConfirm={() => run(() => nodesApi.action(node.id, "revoke", { reason: reason || undefined }))} />
            <p className="text-xs text-muted">Revoking cancels every lease at once and cannot be undone; the device must pair again.</p>
          </div>
        )}
      </article>
    </Card>
  );
}

function PairPanel({ onCreated }: { onCreated: () => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [issued, setIssued] = useState<{ code: string; expires: string; name: string } | null>(null);
  const origin = typeof window === "undefined" ? "" : window.location.origin;

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const r = await nodesApi.create(name.trim());
      setIssued({ code: r.pairing_code, expires: r.expires_at, name: r.node.name });
      setName("");
      onCreated();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="Pair a device">
      <div className="flex flex-col gap-3">
        <p className="text-sm text-muted">
          A node runs on your own computer and connects out to NEXUS; nothing on the device listens for connections.
          It only runs jobs that NEXUS signed for it, inside folders you grant here.
        </p>
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); if (name.trim()) void create(); }}>
          <div className="min-w-60 flex-1">
            <Field id="node-name" label="Device name" placeholder="e.g. Office laptop" value={name} maxLength={100}
              onChange={(e) => setName(e.target.value)} />
          </div>
          <Button type="submit" disabled={busy || !name.trim()}>Create pairing code</Button>
        </form>
        <ErrorNote error={error} />
        {issued && (
          <div role="status" className="flex flex-col gap-2 rounded-ctl border border-primary/40 bg-primary/5 p-4 text-sm">
            <p>Pairing code for <strong>{issued.name}</strong>. It works once and expires {formatTime(issued.expires)}. It is not shown again.</p>
            <p className="font-mono text-2xl tracking-widest">{issued.code}</p>
            <p className="text-muted">On the device, from the <code>apps/local-node</code> folder (Python 3.11+, <code>pip install -r requirements.txt</code>):</p>
            <pre className="overflow-x-auto rounded-ctl border border-line bg-canvas p-3 text-xs">
{`python -m nexus_node pair --server ${origin} --code ${issued.code} --share docs=C:\\path\\to\\folder
python -m nexus_node run`}
            </pre>
            <p className="text-muted">Add <code>:rw</code> after a folder to offer creating new files in it. Then confirm the device below.</p>
            <Button variant="ghost" className="self-start" onClick={() => setIssued(null)}>Done</Button>
          </div>
        )}
      </div>
    </Card>
  );
}

function argsSummary(j: NodeJob) {
  const a = j.args as { root?: string; path?: string; code?: string };
  if (a.root !== undefined) return `${a.root}/${a.path ?? ""}`;
  if (a.code) return a.code.split("\n")[0].slice(0, 60);
  return "";
}

function JobsTable({ jobs, nodes }: { jobs: NodeJob[]; nodes: LocalNode[] }) {
  const name = (id: string) => nodes.find((n) => n.id === id)?.name ?? "removed device";
  if (!jobs.length) return <p className="text-sm text-muted">No jobs yet. Jobs appear when an agent uses a local tool.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] text-left text-sm">
        <caption className="sr-only">Recent local node jobs</caption>
        <thead className="text-xs text-muted uppercase">
          <tr><th className="py-2 pr-3">Created</th><th className="pr-3">Device</th><th className="pr-3">Tool</th><th className="pr-3">Target</th><th className="pr-3">Status</th><th>Detail</th></tr>
        </thead>
        <tbody>
          {jobs.map((j) => (
            <tr key={j.id} className="border-t border-line align-top">
              <td className="py-2 pr-3 whitespace-nowrap text-muted">{formatTime(j.created_at)}</td>
              <td className="pr-3">{name(j.node_id)}</td>
              <td className="pr-3 font-mono text-xs">{j.tool ?? j.capability}</td>
              <td className="max-w-56 truncate pr-3 font-mono text-xs" title={argsSummary(j)}>{argsSummary(j)}</td>
              <td className="pr-3"><WorkStatus status={j.status} /></td>
              <td className="text-xs text-muted">
                {j.error ?? (j.status === "leased" ? `lease until ${formatTime(j.lease_expires_at)}` : j.has_receipt ? "signed receipt verified" : "")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function NodesView() {
  const { can } = useSession();
  const [nodes, setNodes] = useState<LocalNode[] | null>(null);
  const [jobs, setJobs] = useState<NodeJob[]>([]);
  const [catalog, setCatalog] = useState<NodeCatalog | null>(null);
  const [showRevoked, setShowRevoked] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(() => {
    Promise.all([nodesApi.list(showRevoked), nodesApi.jobs()])
      .then(([n, j]) => {
        setNodes(n);
        setJobs(j.items);
        setError(null);
      })
      .catch(setError);
  }, [showRevoked]);

  useEffect(() => {
    load();
    nodesApi.catalog().then(setCatalog).catch(() => undefined);
    const id = setInterval(load, 10_000); // device heartbeats are not pushed as events; poll gently
    return () => clearInterval(id);
  }, [load]);
  useLiveEvents(useCallback((e) => { if (e.type === "task_event" || e.type === "approval") load(); }, [load]));

  const waiting = useMemo(() => nodes?.filter((n) => n.status === "pending").length ?? 0, [nodes]);

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Local Nodes</h1>
          <p className="mt-1 max-w-3xl text-sm text-muted">
            Devices that let agents read folders you choose, create new files and run code in an offline sandbox.
            Every job is signed by NEXUS, leased to one device for a short time and verified on the device before it runs.
          </p>
        </div>
        {catalog && (
          <p className="text-xs text-muted">
            Server key fingerprint
            <span className="block font-mono text-[11px] text-fg">{catalog.server_fingerprint}</span>
          </p>
        )}
      </header>

      <ErrorNote error={error} />
      {waiting > 0 && (
        <p role="status" className="rounded-ctl border border-warning/40 bg-warning/10 px-3 py-2 text-sm text-warning">
          {waiting} device{waiting === 1 ? " is" : "s are"} waiting for you to confirm the fingerprint.
        </p>
      )}

      {can("nodes:manage") && <PairPanel onCreated={load} />}

      <section aria-label="Devices" className="flex flex-col gap-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">Devices</h2>
          <label className="flex items-center gap-2 text-sm text-muted">
            <input type="checkbox" checked={showRevoked} onChange={(e) => setShowRevoked(e.target.checked)} /> Show revoked
          </label>
        </div>
        {nodes === null && !error && <p className="text-sm text-muted">Loading…</p>}
        {nodes?.length === 0 && <Card><p className="text-sm text-muted">No devices are paired yet.</p></Card>}
        <div className={cx("grid gap-4", (nodes?.length ?? 0) > 1 && "xl:grid-cols-2")}>
          {nodes?.map((n) => <NodeCard key={`${n.id}-${n.status}`} node={n} catalog={catalog} onChanged={load} />)}
        </div>
      </section>

      <Card title="Recent jobs">
        <JobsTable jobs={jobs} nodes={nodes ?? []} />
      </Card>
    </div>
  );
}
