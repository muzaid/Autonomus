"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, cx, formatTime } from "@/components/ui";
import { work, wsUrl, type Message, type VoiceProviderName, type VoiceProviders, type VoiceSession } from "@/lib/api";
import { voiceApi } from "@/lib/api";
import { SentenceChunker, clean } from "@/lib/voice/chunker";
import { STATE_LABEL, next, type VoiceState } from "@/lib/voice/machine";
import {
  BrowserSpeechInput,
  BrowserSpeechOutput,
  ServerSpeechInput,
  ServerSpeechOutput,
  SpeechQueue,
  capabilities,
  type SpeechInput,
} from "@/lib/voice/speech";

type Setup = {
  mode: VoiceSession["mode"];
  stt: VoiceProviderName;
  tts: VoiceProviderName;
  retention: VoiceSession["transcript_retention"];
};

const ORB: Record<VoiceState, string> = {
  idle: "from-primary/30 to-primary/5",
  listening: "from-danger/50 to-primary/20 scale-110",
  thinking: "from-primary/40 to-surface-2 animate-pulse",
  speaking: "from-success/40 to-primary/20 scale-105",
  muted: "from-slate-500/30 to-surface-2",
  reconnecting: "from-warning/40 to-surface-2 animate-pulse",
  error: "from-danger/40 to-surface-2",
  ended: "from-slate-500/20 to-surface-2",
};

function SetupPanel({ providers, onStart }: { providers: VoiceProviders | null; onStart: (s: Setup) => void }) {
  const caps = capabilities();
  const serverOk = providers?.stt.find((p) => p.name === "openai_compatible")?.available === true;
  const [s, setS] = useState<Setup>({
    mode: "push_to_talk",
    stt: caps.browserRecognition || !serverOk ? "browser" : "openai_compatible",
    tts: caps.browserSynthesis || !serverOk ? "browser" : "openai_compatible",
    retention: "keep",
  });
  const radio = (name: keyof Setup, value: string, label: string, disabled = false, hint?: string) => (
    <label className={cx("flex items-start gap-2 text-sm", disabled && "opacity-50")}>
      <input type="radio" name={name} checked={s[name] === value} disabled={disabled}
             onChange={() => setS({ ...s, [name]: value } as Setup)} className="mt-1" />
      <span>{label}{hint && <span className="block text-xs text-muted">{hint}</span>}</span>
    </label>
  );
  return (
    <Card title="Start a voice session">
      <div className="grid gap-5 md:grid-cols-2">
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-xs text-muted uppercase">Mode</legend>
          {radio("mode", "push_to_talk", "Push to talk", false, "Hold the button (or the Space bar) while you speak.")}
          {radio("mode", "hands_free", "Hands-free", false, "The microphone stays on between turns, with a clear listening indicator.")}
        </fieldset>
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-xs text-muted uppercase">Transcript retention</legend>
          {radio("retention", "keep", "Keep transcript")}
          {radio("retention", "30d", "Delete 30 days after the session")}
          {radio("retention", "none", "Delete when the session ends")}
        </fieldset>
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-xs text-muted uppercase">Speech recognition</legend>
          {radio("stt", "browser", "Browser", !caps.browserRecognition,
            caps.browserRecognition ? providers?.stt[0]?.note : "Not available in this browser.")}
          {radio("stt", "openai_compatible", "Server", !serverOk || !caps.mediaRecorder,
            serverOk ? "Audio is sent to the configured API, transcribed in memory, never stored." : "Needs NEXUS_OPENAI_API_KEY on the server.")}
        </fieldset>
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-xs text-muted uppercase">Spoken replies</legend>
          {radio("tts", "browser", "Browser voices", !caps.browserSynthesis, caps.browserSynthesis ? "Voices installed on this device." : "Not available in this browser.")}
          {radio("tts", "openai_compatible", "Server voices", !serverOk, serverOk ? undefined : "Needs NEXUS_OPENAI_API_KEY on the server.")}
        </fieldset>
      </div>
      <div className="mt-5 rounded-ctl border border-line bg-surface-2/50 p-3 text-xs text-muted">
        <p><strong className="text-fg">Privacy:</strong> NEXUS never stores audio. The microphone is only used while the listening indicator is on.
          Transcripts follow the retention you choose and can be deleted at any time.</p>
        <p className="mt-1"><strong className="text-fg">Safety:</strong> voice cannot approve actions. Sending, paying or deleting by voice gets a read-back and a draft — the action still needs your approval on screen.</p>
        {!caps.secureContext && <p className="mt-1 text-warning">This page is not a secure context; browsers only allow microphones on HTTPS or localhost.</p>}
      </div>
      <Button className="mt-4" onClick={() => onStart(s)} disabled={!caps.microphone && s.stt === "openai_compatible"}>Start voice session</Button>
    </Card>
  );
}

function History({ onOpen }: { onOpen: (id: string) => void }) {
  const [items, setItems] = useState<VoiceSession[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(() => voiceApi.sessions().then((p) => setItems(p.items)).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <Card title="Past sessions">
      <ErrorNote error={error} />
      <ul className="divide-y divide-line text-sm">
        {items?.map((v) => (
          <li key={v.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
            <button className="text-left text-primary hover:underline" onClick={() => onOpen(v.id)}>
              {formatTime(v.started_at)} · {v.mode.replaceAll("_", " ")}
            </button>
            <span className="text-xs text-muted">
              {v.status} · transcript {v.meta.transcript_deleted ? "deleted" : v.transcript_retention}
              {!v.meta.transcript_deleted && (
                <button className="ml-3 text-danger underline" onClick={() => voiceApi.deleteTranscript(v.id).then(load).catch(setError)}>Delete transcript</button>
              )}
            </span>
          </li>
        ))}
        {items?.length === 0 && <li className="py-2 text-muted">No voice sessions yet.</li>}
      </ul>
    </Card>
  );
}

function Transcript({ messages, partial, reply = "", onGoal }: { messages: Message[]; partial: string; reply?: string; onGoal: (m: Message) => void }) {
  const bottom = useRef<HTMLLIElement>(null);
  useEffect(() => {
    void bottom.current?.scrollIntoView({ block: "end" });
  }, [messages, partial, reply]);
  return (
    <ol className="flex max-h-[42vh] flex-col gap-3 overflow-y-auto pr-1" aria-live="polite" aria-label="Live transcript">
      {messages.map((m) => (
        <li key={m.id} className="text-sm">
          <span className={cx("mr-2 font-semibold", m.role === "user" ? "text-primary" : "text-success")}>
            {m.role === "user" ? "You" : m.agent_name === "voice_safety" ? "NEXUS (safety)" : "NEXUS"}:
          </span>
          <span className="whitespace-pre-wrap">{m.content}</span>
          {Boolean(m.meta?.interrupted) && <span className="ml-2 text-xs text-warning">(interrupted)</span>}
          {typeof (m.meta?.voice as { confidence?: number } | undefined)?.confidence === "number" && (
            <span className="ml-2 text-xs text-muted">({Math.round(((m.meta.voice as { confidence: number }).confidence) * 100)}% sure)</span>
          )}
          {Boolean(m.meta?.suggest_goal) && (
            <button className="ml-2 text-xs text-primary underline" onClick={() => onGoal(m)}>Create goal from this</button>
          )}
        </li>
      ))}
      {partial && <li className="text-sm text-muted italic"><span className="mr-2 font-semibold not-italic">You:</span>{partial}</li>}
      {reply && <li className="text-sm"><span className="mr-2 font-semibold text-success">NEXUS:</span>{reply}<span aria-hidden className="ml-0.5 animate-pulse">▍</span></li>}
      <li ref={bottom} aria-hidden />
    </ol>
  );
}

function Room({ session, providers, onEnded }: { session: VoiceSession; providers: VoiceProviders | null; onEnded: () => void }) {
  const [state, setStateRaw] = useState<VoiceState>("idle");
  const stateRef = useRef<VoiceState>("idle");
  const setState = useCallback((to: VoiceState) => {
    const n = next(stateRef.current, to);
    stateRef.current = n;
    setStateRaw(n);
  }, []);
  const [messages, setMessages] = useState<Message[]>([]);
  const [partial, setPartial] = useState("");
  const [reply, setReply] = useState("");
  const [level, setLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [textMode, setTextMode] = useState(false);
  const [draft, setDraft] = useState("");
  const [speakReplies, setSpeakReplies] = useState(true);
  const [voices, setVoices] = useState<{ id: string; label: string }[]>([]);
  const [voiceId, setVoiceId] = useState<string | null>(session.voice);
  const [mics, setMics] = useState<MediaDeviceInfo[]>([]);
  const [speakers, setSpeakers] = useState<MediaDeviceInfo[]>([]);
  const [micId, setMicId] = useState<string | null>(null);
  const [goalLink, setGoalLink] = useState<string | null>(null);

  const ws = useRef<WebSocket | null>(null);
  const disposed = useRef(false); // set on unmount; separate from voice state so remounts work
  const streaming = useRef(false);
  const interrupted = useRef(false); // after barge-in, drop any remaining speech for this reply
  const input = useRef<SpeechInput | null>(null);
  const chunker = useRef(new SentenceChunker());
  const handsFree = session.mode === "hands_free";
  const [out] = useState(() =>
    session.tts_provider === "browser" ? new BrowserSpeechOutput() : new ServerSpeechOutput(providers?.server_voices ?? []),
  );
  const listenRef = useRef<() => void>(() => undefined);
  const connectRef = useRef<(attempt?: number) => Promise<WebSocket>>(() => Promise.reject(new Error("not ready")));
  const [queue] = useState(() => new SpeechQueue(out));
  useEffect(() => {
    queue.setHooks({
      onStart: () => setState("speaking"),
      onIdle: () => {
        if (stateRef.current !== "speaking") return;
        setState("idle");
        if (handsFree) listenRef.current();
      },
      onError: (m) => setError(m),
    });
  }, [queue, handsFree, setState]);
  const speakRef = useRef(speakReplies);
  useEffect(() => {
    speakRef.current = speakReplies;
  }, [speakReplies]);

  // ---- chat socket with reconnection
  const connect = useCallback(async (attempt = 0): Promise<WebSocket> => {
    if (ws.current && ws.current.readyState === WebSocket.OPEN) return ws.current;
    const { ticket } = await work.wsTicket();
    const s = new WebSocket(wsUrl("/api/v1/ws/chat", ticket));
    await new Promise<void>((resolve, reject) => {
      s.onopen = () => resolve();
      s.onerror = () => reject(new Error("Could not connect"));
    });
    s.onmessage = (m) => {
      const d = JSON.parse(m.data);
      if (d.type === "ack") {
        setMessages((prev) => [...prev, d.message]);
        setPartial("");
        streaming.current = true;
        setState("thinking");
      } else if (d.type === "delta") {
        const sentences = chunker.current.push(d.text);
        if (speakRef.current && !interrupted.current) queue.enqueue(sentences);
        setPartial("");
        setReply((r) => r + d.text);
      } else if (d.type === "done") {
        streaming.current = false;
        setReply("");
        setMessages((prev) => [...prev, d.message]);
        const rest = d.gated ? [clean(d.message.content)] : chunker.current.flush();
        if (speakRef.current && !interrupted.current) queue.enqueue(rest);
        if (!queue.busy) {
          setState("idle");
          if (handsFree) listenRef.current();
        }
      } else if (d.type === "error") {
        streaming.current = false;
        setReply("");
        setError(d.message);
        setState("idle");
      }
    };
    s.onclose = () => {
      if (ws.current === s) ws.current = null;
      streaming.current = false;
      if (disposed.current || stateRef.current === "ended") return;
      setState("reconnecting");
      setTimeout(() => {
        connectRef.current(attempt + 1).then(() => setState("idle")).catch(() => setState("error"));
      }, Math.min(10000, 500 * 2 ** attempt));
    };
    ws.current = s;
    return s;
  }, [handsFree, queue, setState]);

  useEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  useEffect(() => {
    disposed.current = false;
    voiceApi.session(session.id).then((d) => setMessages(d.messages)).catch((e) => setError(String(e?.message ?? e)));
    connect().catch(() => setError("Could not connect to the conversation stream"));
    out.voices().then(setVoices).catch(() => undefined);
    return () => {
      disposed.current = true;
      input.current?.abort();
      queue.cancel();
      ws.current?.close();
    };
  }, [session.id, connect, out, queue]);

  useEffect(() => {
    out.setVoice(voiceId);
  }, [voiceId, out]);

  const loadDevices = useCallback(() => {
    navigator.mediaDevices?.enumerateDevices().then((d) => {
      setMics(d.filter((x) => x.kind === "audioinput"));
      setSpeakers(d.filter((x) => x.kind === "audiooutput"));
    }).catch(() => undefined);
  }, []);

  const send = useCallback(async (text: string, confidence: number | null, spoken: boolean) => {
    try {
      const s = await connect();
      chunker.current = new SentenceChunker();
      interrupted.current = false;
      s.send(JSON.stringify({
        type: "message", conversation_id: session.conversation_id, content: text,
        ...(spoken ? { voice: { confidence } } : {}),
      }));
    } catch {
      setError("Not connected; your words were not sent. Try again.");
      setState("idle");
    }
  }, [connect, session.conversation_id, setState]);

  const interrupt = useCallback(() => {
    interrupted.current = true;
    queue.cancel();
    if (streaming.current) ws.current?.send(JSON.stringify({ type: "cancel" }));
  }, [queue]);

  const startListening = useCallback(async () => {
    if (stateRef.current === "muted" || stateRef.current === "ended") return;
    interrupt(); // barge-in: speaking stops the moment you talk
    setError(null);
    let heard = false;
    const ev = {
      onPartial: (t: string) => {
        heard ||= Boolean(t);
        setPartial(t);
      },
      onFinal: (text: string, conf: number | null) => {
        heard = true;
        setPartial(text);
        void send(text, conf, true);
      },
      onError: (m: string) => {
        setError(m);
        setState("error");
      },
      onEnd: () => {
        setLevel(0);
        if (stateRef.current === "listening") {
          setState("idle");
          if (!heard) setError("Nothing was heard. Hold the button while you speak, or use text mode.");
        }
      },
      onLevel: setLevel,
    };
    input.current =
      session.stt_provider === "browser"
        ? new BrowserSpeechInput(ev, { continuous: handsFree })
        : new ServerSpeechInput(ev, { deviceId: micId, autoStop: handsFree });
    try {
      setState("listening");
      await input.current.start();
      loadDevices();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the microphone");
      setState("error");
    }
  }, [handsFree, interrupt, loadDevices, micId, send, session.stt_provider, setState]);

  useEffect(() => {
    listenRef.current = () => void startListening();
  }, [startListening]);

  const stopListening = useCallback(() => input.current?.stop(), []);

  // Space bar push-to-talk (ignored while typing in a field)
  useEffect(() => {
    if (handsFree) return;
    const isField = (t: EventTarget | null) => t instanceof HTMLElement && ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName);
    const down = (e: KeyboardEvent) => {
      if (e.code === "Space" && !e.repeat && !isField(e.target)) {
        e.preventDefault();
        void startListening();
      }
    };
    const up = (e: KeyboardEvent) => {
      if (e.code === "Space" && !isField(e.target)) {
        e.preventDefault();
        stopListening();
      }
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, [handsFree, startListening, stopListening]);

  function toggleMute() {
    if (state === "muted") {
      setState("idle");
      if (handsFree) void startListening();
    } else {
      input.current?.abort();
      setPartial("");
      setState("muted");
    }
  }

  async function end() {
    input.current?.abort();
    queue.cancel();
    setState("ended");
    ws.current?.close();
    try {
      await voiceApi.end(session.id);
    } finally {
      onEnded();
    }
  }

  async function submitText(e: FormEvent) {
    e.preventDefault();
    const t = draft.trim();
    if (!t) return;
    setDraft("");
    interrupt();
    await send(t, null, false);
  }

  async function goalFrom(reply: Message) {
    const idx = messages.findIndex((m) => m.id === reply.id);
    const utterance = [...messages.slice(0, idx)].reverse().find((m) => m.role === "user");
    if (!utterance) return;
    try {
      const g = await work.createGoal({ title: utterance.content.slice(0, 120), objective: utterance.content,
        conversation_id: session.conversation_id ?? undefined, require_plan_review: true });
      setGoalLink(g.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create the goal");
    }
  }

  const listening = state === "listening";
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
          <span>Voice session <span className="font-mono">{session.id.slice(0, 8)}</span> · private to you</span>
          <span>Audio stored: never · Transcript: {session.transcript_retention === "keep" ? "kept" : session.transcript_retention === "30d" ? "deleted after 30 days" : "deleted at end"}</span>
        </div>
        {handsFree && state !== "muted" && state !== "ended" && (
          <p role="status" className="mt-3 flex items-center gap-2 rounded-ctl border border-danger/50 bg-danger/10 px-3 py-2 text-sm text-danger">
            <span aria-hidden className="h-2.5 w-2.5 animate-pulse rounded-full bg-danger" /> Hands-free: the microphone turns on automatically between turns.
          </p>
        )}
        <div className="flex flex-col items-center gap-3 py-6">
          <div
            aria-hidden
            className={cx("h-36 w-36 rounded-full bg-radial-[at_50%_40%] shadow-[0_0_60px_-10px_var(--primary)] transition-transform duration-200", ORB[state])}
            style={{ boxShadow: listening ? `0 0 ${20 + level * 600}px -6px var(--danger)` : undefined, background: undefined }}
          >
            <div className={cx("h-full w-full rounded-full bg-gradient-to-b", ORB[state])} />
          </div>
          <p className="text-lg font-semibold" role="status" aria-live="polite">
            {listening && <span aria-hidden className="mr-2 inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-danger" />}
            {STATE_LABEL[state]}
          </p>
          {messages.length === 0 && !partial && <p className="text-muted">“What would you like me to work on?”</p>}
        </div>
        <p className="mb-2 text-xs text-muted uppercase">Live transcript</p>
        <Transcript messages={messages} partial={partial} reply={reply} onGoal={goalFrom} />
        {goalLink && <p className="mt-2 text-sm">Draft goal created — <Link className="text-primary underline" href={`/app/projects/${goalLink}`}>review the plan</Link>. Nothing runs until you approve.</p>}
        {error && <p role="alert" className="mt-3 rounded-ctl border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger">{error}</p>}
      </Card>

      <Card>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="ghost" onClick={toggleMute} aria-pressed={state === "muted"}>{state === "muted" ? "Unmute" : "Mute"}</Button>
          <Button variant="ghost" onClick={() => { interrupt(); setState("idle"); }} disabled={state !== "speaking" && state !== "thinking"}>Interrupt</Button>
          {handsFree ? (
            <Button onClick={() => (listening ? stopListening() : void startListening())} disabled={state === "muted"}>
              {listening ? "Stop listening" : "Start listening"}
            </Button>
          ) : (
            <Button
              onPointerDown={(e) => { e.preventDefault(); void startListening(); }}
              onPointerUp={stopListening}
              onPointerLeave={() => listening && stopListening()}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.repeat) void startListening(); }}
              onKeyUp={(e) => { if (e.key === "Enter") stopListening(); }}
              disabled={state === "muted"}
              aria-label="Push to talk: hold to speak"
              className={cx(listening && "bg-danger text-white hover:bg-danger")}
            >
              {listening ? "Listening… release to send" : "Hold to talk (or Space)"}
            </Button>
          )}
          <Button variant="ghost" onClick={() => setTextMode((t) => !t)} aria-pressed={textMode}>{textMode ? "Hide text" : "Text mode"}</Button>
          <Button variant="danger" onClick={end}>End session</Button>
        </div>
        {textMode && (
          <form onSubmit={submitText} className="mt-3 flex gap-2">
            <label htmlFor="voice-text" className="sr-only">Type instead of speaking</label>
            <input id="voice-text" value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={20000} placeholder="Type instead of speaking"
              className="flex-1 rounded-ctl border border-line bg-canvas px-3 py-2 text-sm" />
            <Button type="submit" disabled={!draft.trim()}>Send</Button>
          </form>
        )}
        <div className="mt-4 grid gap-3 text-sm md:grid-cols-3">
          <label className="flex flex-col gap-1 text-muted">
            Microphone {session.stt_provider === "browser" && <span className="text-xs">(browser recognition uses the system default)</span>}
            <select value={micId ?? ""} onChange={(e) => setMicId(e.target.value || null)} onFocus={loadDevices}
              disabled={session.stt_provider === "browser"} className="rounded-ctl border border-line bg-canvas px-2 py-1.5 text-fg">
              <option value="">Default microphone</option>
              {mics.map((m) => <option key={m.deviceId} value={m.deviceId}>{m.label || "Microphone"}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-muted">
            Output {session.tts_provider === "browser" && <span className="text-xs">(browser voices use the system default)</span>}
            <select disabled={session.tts_provider === "browser" || speakers.length === 0} onFocus={loadDevices}
              className="rounded-ctl border border-line bg-canvas px-2 py-1.5 text-fg">
              <option value="">Default speaker</option>
              {speakers.map((m) => <option key={m.deviceId} value={m.deviceId}>{m.label || "Speaker"}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-muted">
            Voice
            <select value={voiceId ?? ""} onChange={(e) => { setVoiceId(e.target.value || null); void voiceApi.update(session.id, { voice: e.target.value || null }); }}
              className="rounded-ctl border border-line bg-canvas px-2 py-1.5 text-fg">
              <option value="">Default voice</option>
              {voices.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
            </select>
          </label>
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" checked={speakReplies} onChange={(e) => { setSpeakReplies(e.target.checked); if (!e.target.checked) queue.cancel(); }} />
          Speak replies aloud (captions are always shown)
        </label>
      </Card>
    </div>
  );
}

export default function VoiceView() {
  const { can } = useSession();
  const [providers, setProviders] = useState<VoiceProviders | null>(null);
  const [session, setSession] = useState<VoiceSession | null>(null);
  const [viewing, setViewing] = useState<(VoiceSession & { messages: Message[] }) | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [historyKey, setHistoryKey] = useState(0);

  useEffect(() => {
    voiceApi.providers().then(setProviders).catch(setError);
  }, []);

  async function start(s: Setup) {
    setError(null);
    try {
      setSession(await voiceApi.start({ mode: s.mode, stt_provider: s.stt, tts_provider: s.tts, transcript_retention: s.retention }));
      setViewing(null);
    } catch (err) {
      setError(err);
    }
  }

  if (!can("voice:use")) return <p className="text-muted">Your role does not include voice.</p>;
  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-5">
      <div>
        <h1 className="text-2xl font-semibold">Voice Assistant</h1>
        <p className="text-muted">Talk to NEXUS. Every word is captioned, and you can switch to typing at any time.</p>
      </div>
      <ErrorNote error={error} />
      {session ? (
        <Room key={session.id} session={session} providers={providers}
              onEnded={() => { setSession(null); setHistoryKey((k) => k + 1); }} />
      ) : (
        <>
          <SetupPanel providers={providers} onStart={start} />
          {viewing && (
            <Card title={`Transcript · ${formatTime(viewing.started_at)}`}>
              <Transcript messages={viewing.messages} partial="" onGoal={() => undefined} />
              {viewing.messages.length === 0 && <p className="text-sm text-muted">No transcript (deleted or empty).</p>}
              <button className="mt-3 text-xs text-muted underline" onClick={() => setViewing(null)}>Close</button>
            </Card>
          )}
          <History key={historyKey} onOpen={(id) => voiceApi.session(id).then(setViewing).catch(setError)} />
        </>
      )}
    </div>
  );
}
