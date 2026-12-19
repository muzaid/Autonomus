"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useSession } from "@/components/session";
import { Button, ErrorNote, cx, formatTime } from "@/components/ui";
import { work, wsUrl, type Conversation, type Message } from "@/lib/api";

type Pending = { text: string } | null;

export default function ChatPage() {
  const { can } = useSession();
  const router = useRouter();
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [pending, setPending] = useState<Pending>(null);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<unknown>(null);
  const ws = useRef<WebSocket | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const loadConvs = useCallback(() => work.conversations().then((p) => setConvs(p.items)).catch(setError), []);
  useEffect(() => {
    void loadConvs();
  }, [loadConvs]);
  useEffect(() => {
    if (active) work.messages(active).then(setMessages).catch(setError);
  }, [active]);
  useEffect(() => {
    void bottom.current?.scrollIntoView({ block: "end" });
  }, [messages, pending]);
  useEffect(() => () => ws.current?.close(), []);

  async function socket(): Promise<WebSocket> {
    if (ws.current && ws.current.readyState === WebSocket.OPEN) return ws.current;
    const { ticket } = await work.wsTicket();
    const s = new WebSocket(wsUrl("/api/v1/ws/chat", ticket));
    await new Promise<void>((resolve, reject) => {
      s.onopen = () => resolve();
      s.onerror = () => reject(new Error("Could not connect to the chat stream"));
    });
    s.onmessage = (m) => {
      const data = JSON.parse(m.data);
      if (data.type === "ack") setMessages((prev) => [...prev, data.message]);
      else if (data.type === "delta") setPending((p) => ({ text: (p?.text ?? "") + data.text }));
      else if (data.type === "done") {
        setPending(null);
        setMessages((prev) => [...prev, data.message]);
        void loadConvs();
      } else if (data.type === "error") {
        setPending(null);
        setError(new Error(data.message));
      }
    };
    s.onclose = () => {
      ws.current = null;
      setPending(null);
    };
    ws.current = s;
    return s;
  }

  async function send(e?: FormEvent) {
    e?.preventDefault();
    const content = draft.trim();
    if (!content || pending) return;
    setError(null);
    try {
      let cid = active;
      if (!cid) {
        const c = await work.createConversation();
        cid = c.id;
        setActive(c.id);
        setMessages([]);
      }
      const s = await socket();
      setDraft("");
      setPending({ text: "" });
      s.send(JSON.stringify({ type: "message", conversation_id: cid, content }));
    } catch (err) {
      setPending(null);
      setError(err);
    }
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  }

  async function runAsGoal(m: Message) {
    try {
      const g = await work.createGoal({
        title: m.content.split("\n")[0].slice(0, 120),
        objective: m.content,
        conversation_id: m.conversation_id,
      });
      router.push(`/app/projects/${g.id}`);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="mx-auto flex h-[calc(100vh-11rem)] max-w-6xl gap-4">
      <aside className="hidden w-64 shrink-0 flex-col gap-2 overflow-y-auto rounded-2xl border border-line bg-surface p-3 md:flex">
        <Button
          variant="ghost"
          onClick={() => {
            setActive(null);
            setMessages([]);
          }}
        >
          New conversation
        </Button>
        <ul className="flex flex-col gap-1 text-sm" aria-label="Conversations">
          {convs.map((c) => (
            <li key={c.id}>
              <button
                onClick={() => setActive(c.id)}
                aria-current={c.id === active ? "true" : undefined}
                className={cx(
                  "w-full truncate rounded-ctl px-3 py-2 text-left",
                  c.id === active ? "bg-primary/15 text-primary" : "text-muted hover:bg-surface-2",
                )}
              >
                {c.title}
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col rounded-2xl border border-line bg-surface">
        <div className="flex-1 overflow-y-auto p-4" aria-live="polite">
          {messages.length === 0 && !pending && (
            <div className="grid h-full place-items-center text-center text-muted">
              <div>
                <p className="text-lg text-fg">Ask NEXUS anything</p>
                <p className="mt-1 text-sm">For multi-step work, send it and choose “Run as goal” to let agents plan it.</p>
              </div>
            </div>
          )}
          <ol className="flex flex-col gap-4">
            {messages.map((m) => (
              <li key={m.id} className={cx("flex flex-col gap-1", m.role === "user" ? "items-end" : "items-start")}>
                <div
                  className={cx(
                    "max-w-[85%] rounded-2xl px-4 py-2.5 text-sm whitespace-pre-wrap",
                    m.role === "user" ? "bg-primary/15 text-fg" : "border border-line bg-surface-2",
                  )}
                >
                  {m.content}
                  {Boolean(m.meta?.interrupted) && <span className="mt-1 block text-xs text-warning">(interrupted)</span>}
                </div>
                <div className="flex items-center gap-3 text-xs text-muted">
                  <span>{m.role === "user" ? "You" : "NEXUS"} · {formatTime(m.created_at)}</span>
                  {m.role === "user" && can("goals:write") && (
                    <button className="text-primary hover:underline" onClick={() => runAsGoal(m)}>
                      Run as goal
                    </button>
                  )}
                </div>
              </li>
            ))}
            {pending && (
              <li className="flex flex-col items-start gap-1">
                <div className="max-w-[85%] rounded-2xl border border-line bg-surface-2 px-4 py-2.5 text-sm whitespace-pre-wrap">
                  {pending.text || <span className="text-muted">NEXUS is thinking…</span>}
                </div>
                <button
                  className="text-xs text-muted underline hover:text-fg"
                  onClick={() => ws.current?.send(JSON.stringify({ type: "cancel" }))}
                >
                  Stop
                </button>
              </li>
            )}
          </ol>
          <div ref={bottom} />
        </div>
        <form onSubmit={send} className="border-t border-line p-3">
          <ErrorNote error={error} />
          <div className="mt-2 flex items-end gap-2">
            <label htmlFor="composer" className="sr-only">Message</label>
            <textarea
              id="composer"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKey}
              rows={2}
              maxLength={20000}
              placeholder="Message NEXUS (Enter to send, Shift+Enter for a new line)"
              className="min-h-[3rem] flex-1 resize-y rounded-ctl border border-line bg-canvas px-3 py-2 text-sm focus:border-primary focus:outline-none"
            />
            <Button type="submit" disabled={!draft.trim() || Boolean(pending)}>Send</Button>
          </div>
        </form>
      </section>
    </div>
  );
}
