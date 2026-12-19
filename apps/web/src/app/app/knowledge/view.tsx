"use client";

import { useCallback, useEffect, useState, type ChangeEvent, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, cx, formatTime } from "@/components/ui";
import { AGENT_LABELS, Prose } from "@/components/work-ui";
import { knowledge, type KnowledgeDoc, type Memory, type SearchMode, type SearchResponse } from "@/lib/api";

const KINDS: Memory["kind"][] = ["fact", "preference", "project", "goal", "decision"];
const TEXT_TYPES: Record<string, string> = { md: "text/markdown", markdown: "text/markdown", txt: "text/plain", csv: "text/csv", json: "application/json" };

function Search() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<SearchMode>("auto");
  const [res, setRes] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<unknown>(null);
  async function run(e: FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    try {
      setRes(await knowledge.search(q, mode));
      setError(null);
    } catch (err) {
      setError(err);
    }
  }
  const hits = res?.results ?? null;
  return (
    <Card title="Search">
      <form onSubmit={run} className="flex flex-wrap gap-2" role="search">
        <label htmlFor="kq" className="sr-only">Search memory and documents</label>
        <input id="kq" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search your memories and workspace documents"
          className="min-w-60 flex-1 rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" />
        <label htmlFor="kmode" className="sr-only">Search mode</label>
        <select id="kmode" value={mode} onChange={(e) => setMode(e.target.value as SearchMode)}
          className="rounded-ctl border border-line bg-canvas px-3 py-2 text-sm">
          <option value="auto">Best match</option>
          <option value="keyword">Exact words</option>
          <option value="semantic">By meaning</option>
        </select>
        <Button type="submit">Search</Button>
      </form>
      <ErrorNote error={error} />
      {res?.note && <p role="status" className="mt-2 text-sm text-warning">{res.note}</p>}
      {hits && (
        <ul className="mt-3 flex flex-col gap-2 text-sm" aria-live="polite">
          {hits.length === 0 && <li className="text-muted">No matches.</li>}
          {hits.map((h) => {
            const matched = (h.meta.matched as string[] | undefined) ?? [];
            return (
              <li key={`${h.type}-${h.id}`} className="rounded-ctl border border-line p-3">
                <p className="text-xs text-muted uppercase">
                  {h.type} · {h.title}{h.meta.private ? " · private" : ""}
                  {matched.length > 0 && ` · matched ${matched.map((m) => (m === "semantic" ? "by meaning" : "words")).join(" and ")}`}
                </p>
                <p className="mt-1">{h.snippet}</p>
              </li>
            );
          })}
        </ul>
      )}
      <p className="mt-2 text-xs text-muted">
        {res && !res.semantic_available
          ? "Matching exact words only: meaning-based search needs an embeddings model on the server (NEXUS_EMBEDDING_MODEL)."
          : "Best match combines exact words and meaning."}{" "}
        Agents use the same search (search_knowledge tool) on behalf of the goal owner.
      </p>
    </Card>
  );
}

function MemoryRow({ m, onChange }: { m: Memory; onChange: () => void }) {
  const { can } = useSession();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(m.content);
  const [error, setError] = useState<unknown>(null);
  async function save() {
    try {
      await knowledge.updateMemory(m.id, { content: text });
      setEditing(false);
      onChange();
    } catch (err) {
      setError(err);
    }
  }
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          {editing ? (
            <textarea aria-label="Memory text" value={text} onChange={(e) => setText(e.target.value)} rows={2}
              className="w-full rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" />
          ) : (
            <p className="text-sm">{m.content}</p>
          )}
          <p className="mt-1 text-xs text-muted">
            {m.kind} · {m.scope.replaceAll("_", " ")} · {m.private ? "private to you" : "shared with workspace"} · from {m.source_type}
            {m.expires_at ? ` · deletes ${formatTime(m.expires_at)}` : ""} · confidence {Math.round(m.confidence * 100)}%
          </p>
          <ErrorNote error={error} />
        </div>
        {can("memory:write") && (
          <div className="flex gap-2 text-xs">
            {editing ? (
              <>
                <button className="text-primary underline" onClick={save}>Save</button>
                <button className="text-muted underline" onClick={() => { setEditing(false); setText(m.content); }}>Cancel</button>
              </>
            ) : (
              <button className="text-muted underline hover:text-fg" onClick={() => setEditing(true)}>Correct</button>
            )}
            <button className="text-danger underline" onClick={() => knowledge.deleteMemory(m.id).then(onChange).catch(setError)}>Delete</button>
          </div>
        )}
      </div>
    </li>
  );
}

function Memories() {
  const { can } = useSession();
  const [items, setItems] = useState<Memory[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(() => knowledge.memories().then((p) => setItems(p.items)).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);

  async function add(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    const days = Number(f.get("retention") || 0);
    try {
      await knowledge.addMemory({
        content: String(f.get("content")),
        kind: String(f.get("kind")) as Memory["kind"],
        private: f.get("shared") !== "on",
        retention_days: days > 0 ? days : undefined,
      });
      form.reset();
      setError(null);
      await load();
    } catch (err) {
      setError(err);
    }
  }

  async function exportAll() {
    try {
      const data = await knowledge.exportMemory();
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const a = Object.assign(document.createElement("a"), { href: url, download: `nexus-memory-${data.exported_at.slice(0, 10)}.json` });
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err);
    }
  }

  async function deleteAll() {
    if (!window.confirm("Delete all of your private memories? This cannot be undone.")) return;
    try {
      await knowledge.deleteAllMine();
      await load();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <Card title="Memory">
      {can("memory:write") && (
        <form onSubmit={add} className="mb-4 grid gap-3 md:grid-cols-[1fr_9rem_8rem] md:items-end">
          <Field label="Remember" id="mem-content" name="content" required maxLength={5000} placeholder="e.g. I prefer reports on Mondays" />
          <div className="flex flex-col gap-1.5">
            <label htmlFor="mem-kind" className="text-sm text-muted">Kind</label>
            <select id="mem-kind" name="kind" className="rounded-ctl border border-line bg-canvas px-3 py-2">
              {KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
          </div>
          <Field label="Keep for (days)" id="mem-ret" name="retention" type="number" min={0} max={3650} placeholder="forever" />
          <label className="flex items-center gap-2 text-sm text-muted md:col-span-2">
            <input type="checkbox" name="shared" aria-label="Share with the workspace" /> Share with the workspace (otherwise private to you)
          </label>
          <Button type="submit">Save memory</Button>
        </form>
      )}
      <ErrorNote error={error} />
      <p className="text-xs text-muted">Passwords, keys and other secrets are refused and never stored.</p>
      <ul className="divide-y divide-line">
        {items?.map((m) => <MemoryRow key={m.id} m={m} onChange={load} />)}
        {items?.length === 0 && <li className="py-3 text-sm text-muted">Nothing remembered yet.</li>}
      </ul>
      <div className="mt-3 flex gap-3 text-xs">
        <button className="text-primary underline" onClick={exportAll}>Export as JSON</button>
        {can("memory:write") && <button className="text-danger underline" onClick={deleteAll}>Delete all my private memories</button>}
      </div>
    </Card>
  );
}

function Documents() {
  const { can } = useSession();
  const [docs, setDocs] = useState<KnowledgeDoc[] | null>(null);
  const [open, setOpen] = useState<KnowledgeDoc | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [draft, setDraft] = useState({ title: "", content: "", mime_type: "text/plain" });
  const load = useCallback(() => knowledge.documents().then((p) => setDocs(p.items)).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);

  async function pickFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
    if (!TEXT_TYPES[ext]) return setError(new Error("Only .txt, .md, .csv and .json files are supported for now"));
    if (file.size > 1_000_000) return setError(new Error("Files must be under 1 MB"));
    setDraft({ title: file.name.replace(/\.[^.]+$/, ""), content: await file.text(), mime_type: TEXT_TYPES[ext] });
    setError(null);
  }

  async function upload(e: FormEvent) {
    e.preventDefault();
    try {
      await knowledge.addDocument(draft);
      setDraft({ title: "", content: "", mime_type: "text/plain" });
      setError(null);
      await load();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <Card title="Documents">
      {can("knowledge:write") && (
        <form onSubmit={upload} className="mb-4 flex flex-col gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1.5 text-sm text-muted">
              Load a text file
              <input type="file" accept=".txt,.md,.markdown,.csv,.json" onChange={pickFile} className="text-sm text-fg" />
            </label>
            <div className="min-w-[14rem] flex-1">
              <Field label="Title" id="doc-title" value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} required maxLength={300} />
            </div>
          </div>
          <label htmlFor="doc-content" className="text-sm text-muted">Content</label>
          <textarea id="doc-content" value={draft.content} onChange={(e) => setDraft({ ...draft, content: e.target.value })} rows={4} required
            className="rounded-ctl border border-line bg-canvas px-3 py-2 font-mono text-xs" placeholder="Paste text or load a file" />
          <Button type="submit" className="self-start" disabled={!draft.title || !draft.content}>Add document</Button>
        </form>
      )}
      <ErrorNote error={error} />
      <ul className="divide-y divide-line text-sm">
        {docs?.map((d) => (
          <li key={d.id} className="flex flex-wrap items-center justify-between gap-3 py-2.5">
            <button className="min-w-0 text-left" onClick={() => knowledge.document(d.id).then(setOpen).catch(setError)}>
              <span className="block truncate text-primary hover:underline">{d.title}</span>
              <span className="block text-xs text-muted">
                {d.status === "draft" ? `Draft by ${AGENT_LABELS[d.created_by_agent ?? ""] ?? d.created_by_agent ?? "agent"}` : "Uploaded"} ·{" "}
                {d.mime_type} · {d.size_bytes < 1024 ? `${d.size_bytes} B` : `${(d.size_bytes / 1024).toFixed(1)} KB`} · {formatTime(d.updated_at)}
              </span>
            </button>
            <span className={cx("rounded-full px-2 py-0.5 text-xs", d.status === "draft" ? "bg-warning/15 text-warning" : "bg-surface-2 text-muted")}>{d.status}</span>
          </li>
        ))}
        {docs?.length === 0 && <li className="py-3 text-muted">No documents yet. Drafts written by agents appear here too.</li>}
      </ul>
      {open && (
        <div className="mt-4 rounded-ctl border border-line p-3" role="region" aria-label={`Document ${open.title}`}>
          <div className="mb-2 flex items-center justify-between gap-2">
            <h3 className="font-semibold">{open.title}</h3>
            <div className="flex gap-3 text-xs">
              {can("knowledge:write") && (
                <button className="text-danger underline" onClick={() => {
                  if (window.confirm(`Delete “${open.title}”? This cannot be undone.`))
                    knowledge.deleteDocument(open.id).then(() => { setOpen(null); void load(); }).catch(setError);
                }}>Delete</button>
              )}
              <button className="text-muted underline" onClick={() => setOpen(null)}>Close</button>
            </div>
          </div>
          <div className="max-h-96 overflow-y-auto"><Prose text={open.text_content ?? ""} /></div>
        </div>
      )}
    </Card>
  );
}

export default function KnowledgeView() {
  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5">
      <div>
        <h1 className="text-2xl font-semibold">Knowledge Base</h1>
        <p className="text-muted">What NEXUS remembers and the documents it can use — inspect, correct, export or delete anything.</p>
      </div>
      <Search />
      <Memories />
      <Documents />
    </div>
  );
}
