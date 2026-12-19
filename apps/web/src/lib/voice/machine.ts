// Voice session state model (Product spec §5.3). Invalid transitions are ignored, never thrown.

export type VoiceState = "idle" | "listening" | "thinking" | "speaking" | "muted" | "reconnecting" | "error" | "ended";

const ALLOWED: Record<VoiceState, VoiceState[]> = {
  idle: ["listening", "muted", "thinking", "ended", "reconnecting", "error"],
  listening: ["thinking", "muted", "idle", "error", "ended", "reconnecting"],
  thinking: ["speaking", "listening", "idle", "error", "ended", "reconnecting"],
  speaking: ["listening", "idle", "ended", "error", "muted", "reconnecting"],
  muted: ["listening", "idle", "ended", "thinking"],
  reconnecting: ["listening", "idle", "error", "ended"],
  error: ["idle", "listening", "thinking", "ended"],
  ended: [],
};

export function next(from: VoiceState, to: VoiceState): VoiceState {
  return from === to || ALLOWED[from].includes(to) ? to : from;
}

export const STATE_LABEL: Record<VoiceState, string> = {
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  muted: "Muted — not capturing",
  reconnecting: "Reconnecting…",
  error: "Error",
  ended: "Session ended",
};
