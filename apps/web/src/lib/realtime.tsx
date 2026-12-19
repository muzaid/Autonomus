"use client";

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { work, wsUrl } from "./api";

export type LiveEvent =
  | {
      type: "task_event";
      id: string;
      task_id: string;
      goal_id: string | null;
      task_title: string;
      agent: string | null;
      task_status: string;
      event_type: string;
      from_status: string | null;
      to_status: string | null;
      created_at: string;
      payload: Record<string, unknown>;
    }
  | { type: "agent_status"; agents: Record<string, string> }
  | { type: "approval"; id: string; status: string; tool: string; risk_tier: string; summary: string; task_id: string; created_at: string };

export type ConnState = "connecting" | "open" | "reconnecting" | "closed";
type Listener = (e: LiveEvent) => void;

const LiveContext = createContext<{ state: ConnState; subscribe: (l: Listener) => () => void } | null>(null);

/** One /ws/events connection per tab, shared by every page; reconnects with exponential backoff (max 15 s). */
export function LiveEventsProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<ConnState>("connecting");
  const listeners = useRef(new Set<Listener>());

  useEffect(() => {
    let ws: WebSocket | null = null;
    let stopped = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function connect() {
      try {
        const { ticket } = await work.wsTicket();
        if (stopped) return;
        ws = new WebSocket(wsUrl("/api/v1/ws/events", ticket));
        ws.onopen = () => {
          attempt = 0;
          setState("open");
        };
        ws.onmessage = (m) => {
          const ev = JSON.parse(m.data) as LiveEvent;
          listeners.current.forEach((l) => l(ev));
        };
        ws.onclose = () => !stopped && retry();
      } catch {
        retry();
      }
    }
    function retry() {
      setState("reconnecting");
      attempt += 1;
      timer = setTimeout(connect, Math.min(15000, 500 * 2 ** attempt));
    }
    void connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      ws?.close();
    };
  }, []);

  const subscribe = (l: Listener) => {
    listeners.current.add(l);
    return () => {
      listeners.current.delete(l);
    };
  };
  return <LiveContext.Provider value={{ state, subscribe }}>{children}</LiveContext.Provider>;
}

/** Subscribe to live events. Returns the shared connection state. */
export function useLiveEvents(onEvent: (e: LiveEvent) => void): ConnState {
  const ctx = useContext(LiveContext);
  const handler = useRef(onEvent);
  useEffect(() => {
    handler.current = onEvent;
  }, [onEvent]);
  useEffect(() => ctx?.subscribe((e) => handler.current(e)), [ctx]);
  return ctx?.state ?? "closed";
}
