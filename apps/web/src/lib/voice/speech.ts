// Speech provider abstraction for the browser.
//
// Input:  BrowserSpeechInput (Web Speech API SpeechRecognition, live partial transcripts)
//         ServerSpeechInput  (MediaRecorder + VAD, transcribed by POST /api/v1/voice/stt)
// Output: BrowserSpeechOutput (speechSynthesis, local/OS voices)
//         ServerSpeechOutput  (POST /api/v1/voice/tts, played through an <audio> element)
//
// No audio is ever uploaded for storage; server transcription happens in memory.

import { api } from "../api";
import { startVad } from "./vad";

export type InputEvents = {
  onPartial?: (text: string) => void;
  onFinal: (text: string, confidence: number | null) => void;
  onError: (message: string) => void;
  onEnd?: () => void;
  onLevel?: (level: number) => void;
};

export interface SpeechInput {
  readonly name: "browser" | "openai_compatible";
  readonly livePartials: boolean;
  start(): Promise<void>;
  stop(): void; // finish and deliver what was said
  abort(): void; // discard
}

export interface SpeechOutput {
  readonly name: "browser" | "openai_compatible";
  speak(text: string): Promise<void>; // resolves when this utterance finishes (or is cancelled)
  cancel(): void;
  voices(): Promise<{ id: string; label: string }[]>;
  setVoice(id: string | null): void;
}

// ---- minimal Web Speech typings (not in TypeScript's DOM lib) ----
type SRAlternative = { transcript: string; confidence: number };
type SRResult = { isFinal: boolean; length: number; [i: number]: SRAlternative };
type SREvent = { resultIndex: number; results: { length: number; [i: number]: SRResult } };
interface SR {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onresult: ((e: SREvent) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type SRCtor = new () => SR;

function recognitionCtor(): SRCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: SRCtor; webkitSpeechRecognition?: SRCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function capabilities() {
  const hasWindow = typeof window !== "undefined";
  return {
    browserRecognition: Boolean(recognitionCtor()),
    browserSynthesis: hasWindow && "speechSynthesis" in window,
    microphone: hasWindow && Boolean(navigator.mediaDevices?.getUserMedia),
    mediaRecorder: hasWindow && "MediaRecorder" in window,
    secureContext: hasWindow && window.isSecureContext,
  };
}

const ERROR_TEXT: Record<string, string> = {
  "not-allowed": "Microphone permission was denied. Allow it in the browser's site settings, or use text mode.",
  "service-not-allowed": "This browser blocks its speech service here. Use text mode or the server speech provider.",
  "audio-capture": "No microphone was found.",
  network: "The browser's speech service could not be reached. Check the connection or use the server provider.",
  "language-not-supported": "This language is not supported by the browser's speech service.",
};

export class BrowserSpeechInput implements SpeechInput {
  readonly name = "browser" as const;
  readonly livePartials = true;
  private rec: SR | null = null;
  private finalText = "";
  private finalConf: number[] = [];
  private delivered = false;

  constructor(private ev: InputEvents, private opts: { continuous: boolean; lang?: string }) {}

  async start() {
    const Ctor = recognitionCtor();
    if (!Ctor) throw new Error("This browser has no built-in speech recognition. Choose the server provider or use text mode.");
    this.finalText = "";
    this.finalConf = [];
    this.delivered = false;
    const rec = new Ctor();
    rec.lang = this.opts.lang ?? navigator.language ?? "en-US";
    rec.interimResults = true;
    rec.continuous = this.opts.continuous;
    rec.maxAlternatives = 1;
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) {
          this.finalText += r[0].transcript;
          if (r[0].confidence > 0) this.finalConf.push(r[0].confidence);
        } else interim += r[0].transcript;
      }
      this.ev.onPartial?.((this.finalText + interim).trim());
      if (this.opts.continuous && this.finalText.trim() && !interim) this.deliver();
    };
    rec.onerror = (e) => {
      if (e.error === "no-speech" || e.error === "aborted") return;
      this.ev.onError(ERROR_TEXT[e.error] ?? `Speech recognition error: ${e.error}`);
    };
    rec.onend = () => {
      this.deliver();
      this.ev.onEnd?.();
    };
    this.rec = rec;
    rec.start();
  }

  private deliver() {
    const text = this.finalText.trim();
    if (!text || this.delivered) return;
    const conf = this.finalConf.length ? this.finalConf.reduce((a, b) => a + b, 0) / this.finalConf.length : null;
    this.ev.onFinal(text, conf);
    if (this.opts.continuous) {
      this.finalText = "";
      this.finalConf = [];
    } else this.delivered = true;
  }

  stop() {
    this.rec?.stop();
  }

  abort() {
    this.delivered = true;
    this.rec?.abort();
  }
}

export class ServerSpeechInput implements SpeechInput {
  readonly name = "openai_compatible" as const;
  readonly livePartials = false;
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];
  private stopVad: (() => void) | null = null;
  private discard = false;

  constructor(private ev: InputEvents, private opts: { deviceId?: string | null; autoStop: boolean }) {}

  async start() {
    this.discard = false;
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: this.opts.deviceId ? { deviceId: { exact: this.opts.deviceId } } : true,
    });
    const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m)) ?? "";
    this.recorder = new MediaRecorder(this.stream, mime ? { mimeType: mime } : undefined);
    this.chunks = [];
    this.recorder.ondataavailable = (e) => e.data.size && this.chunks.push(e.data);
    this.recorder.onstop = () => void this.finish();
    this.recorder.start();
    this.stopVad = startVad(this.stream, {
      onLevel: this.ev.onLevel,
      onSpeechEnd: () => this.opts.autoStop && this.stop(),
    });
  }

  private async finish() {
    this.stopVad?.();
    this.stream?.getTracks().forEach((t) => t.stop());
    const blob = new Blob(this.chunks, { type: this.recorder?.mimeType || "audio/webm" });
    this.chunks = [];
    this.ev.onEnd?.();
    if (this.discard || blob.size < 1200) return; // nothing meaningful recorded
    try {
      const b64 = await blobToBase64(blob);
      const res = await api<{ text: string; confidence: number | null }>("/api/v1/voice/stt", {
        method: "POST",
        body: JSON.stringify({ audio_base64: b64, mime_type: blob.type }),
      });
      if (res.text) this.ev.onFinal(res.text, res.confidence);
    } catch (e) {
      this.ev.onError(e instanceof Error ? e.message : "Transcription failed");
    }
  }

  stop() {
    if (this.recorder?.state === "recording") this.recorder.stop();
  }

  abort() {
    this.discard = true;
    this.stop();
  }
}

async function blobToBase64(blob: Blob): Promise<string> {
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

export class BrowserSpeechOutput implements SpeechOutput {
  readonly name = "browser" as const;
  private voiceId: string | null = null;

  async voices() {
    const synth = window.speechSynthesis;
    let list = synth.getVoices();
    if (!list.length) {
      await new Promise<void>((resolve) => {
        const done = () => resolve();
        synth.addEventListener("voiceschanged", done, { once: true });
        setTimeout(done, 1200);
      });
      list = synth.getVoices();
    }
    return list.map((v) => ({ id: v.voiceURI, label: `${v.name} (${v.lang})${v.localService ? "" : " · online"}` }));
  }

  setVoice(id: string | null) {
    this.voiceId = id;
  }

  speak(text: string) {
    return new Promise<void>((resolve) => {
      const u = new SpeechSynthesisUtterance(text);
      const v = this.voiceId ? window.speechSynthesis.getVoices().find((x) => x.voiceURI === this.voiceId) : undefined;
      if (v) u.voice = v;
      u.onend = () => resolve();
      u.onerror = () => resolve();
      window.speechSynthesis.speak(u);
    });
  }

  cancel() {
    window.speechSynthesis.cancel();
  }
}

export class ServerSpeechOutput implements SpeechOutput {
  readonly name = "openai_compatible" as const;
  private voiceId: string | null = null;
  private audio: HTMLAudioElement | null = null;
  private resolveCurrent: (() => void) | null = null;

  constructor(private serverVoices: string[], private sinkId?: string | null) {}

  async voices() {
    return this.serverVoices.map((v) => ({ id: v, label: v }));
  }

  setVoice(id: string | null) {
    this.voiceId = id;
  }

  async speak(text: string) {
    const res = await fetch("/api/v1/voice/tts", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "nexus" },
      body: JSON.stringify({ text, voice: this.voiceId ?? undefined }),
    });
    if (!res.ok) throw new Error(`Text-to-speech failed (${res.status})`);
    const url = URL.createObjectURL(await res.blob());
    await new Promise<void>((resolve) => {
      const a = new Audio(url);
      this.audio = a;
      this.resolveCurrent = resolve;
      const sink = a as HTMLAudioElement & { setSinkId?: (id: string) => Promise<void> };
      if (this.sinkId && sink.setSinkId) void sink.setSinkId(this.sinkId).catch(() => undefined);
      a.onended = () => resolve();
      a.onerror = () => resolve();
      void a.play().catch(() => resolve());
    });
    URL.revokeObjectURL(url);
  }

  cancel() {
    this.audio?.pause();
    this.resolveCurrent?.();
  }
}

export type QueueHooks = { onStart: () => void; onIdle: () => void; onError: (m: string) => void };

/** Plays queued sentences in order; cancel() stops everything immediately (barge-in). */
export class SpeechQueue {
  private queue: string[] = [];
  private playing = false;
  private gen = 0;

  private hooks: QueueHooks = { onStart: () => undefined, onIdle: () => undefined, onError: () => undefined };

  constructor(private out: SpeechOutput, hooks?: QueueHooks) {
    if (hooks) this.hooks = hooks;
  }

  setHooks(hooks: QueueHooks) {
    this.hooks = hooks;
  }

  enqueue(sentences: string[]) {
    this.queue.push(...sentences.filter(Boolean));
    void this.pump();
  }

  get busy() {
    return this.playing || this.queue.length > 0;
  }

  private async pump() {
    if (this.playing) return;
    const gen = this.gen;
    this.playing = true;
    while (this.queue.length && gen === this.gen) {
      const s = this.queue.shift()!;
      this.hooks.onStart();
      try {
        await this.out.speak(s);
      } catch (e) {
        this.hooks.onError(e instanceof Error ? e.message : "Speech output failed");
        break;
      }
    }
    this.playing = false;
    if (gen === this.gen) this.hooks.onIdle();
  }

  cancel() {
    this.gen += 1;
    this.queue = [];
    this.playing = false;
    this.out.cancel();
  }
}
