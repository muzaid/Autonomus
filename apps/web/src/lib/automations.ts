// Schedule form state for the Automations page, kept separate so it can be unit-tested.

import type { AutomationSchedule } from "@/lib/api";

export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export type ScheduleDraft = {
  kind: "interval" | "daily" | "weekly";
  everyHours: string;
  time: string;
  timezone: string;
  days: number[];
};

export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export function draftFromSchedule(s?: AutomationSchedule): ScheduleDraft {
  const base: ScheduleDraft = { kind: "weekly", everyHours: "24", time: "09:00", timezone: browserTimeZone(), days: [0] };
  if (!s) return base;
  if (s.kind === "interval") return { ...base, kind: "interval", everyHours: String(s.every_minutes / 60) };
  if (s.kind === "daily") return { ...base, kind: "daily", time: s.time, timezone: s.timezone };
  return { ...base, kind: "weekly", time: s.time, timezone: s.timezone, days: [...s.days] };
}

/** The API's schedule object, or an error message the form can show. */
export function scheduleFromDraft(d: ScheduleDraft): AutomationSchedule | string {
  if (d.kind === "interval") {
    const hours = Number(d.everyHours);
    if (!Number.isFinite(hours) || hours < 0.25 || hours > 168) return "Choose between 0.25 and 168 hours";
    return { kind: "interval", every_minutes: Math.round(hours * 60) };
  }
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(d.time)) return "Enter a time as HH:MM (24-hour)";
  if (d.kind === "daily") return { kind: "daily", time: d.time, timezone: d.timezone };
  if (!d.days.length) return "Choose at least one day";
  return { kind: "weekly", days: [...d.days].sort((a, b) => a - b), time: d.time, timezone: d.timezone };
}
