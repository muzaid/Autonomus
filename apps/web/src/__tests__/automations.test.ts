import { describe, expect, it } from "vitest";
import type { AutomationSchedule } from "@/lib/api";
import { draftFromSchedule, scheduleFromDraft } from "@/lib/automations";

describe("automation schedule form", () => {
  it("round-trips each schedule kind", () => {
    const schedules: AutomationSchedule[] = [
      { kind: "interval", every_minutes: 90 },
      { kind: "daily", time: "07:15", timezone: "Asia/Tokyo" },
      { kind: "weekly", days: [0, 4], time: "17:30", timezone: "America/New_York" },
    ];
    for (const s of schedules) {
      expect(scheduleFromDraft(draftFromSchedule(s))).toEqual(s);
    }
  });

  it("explains invalid input instead of sending it", () => {
    const d = draftFromSchedule();
    expect(scheduleFromDraft({ ...d, kind: "interval", everyHours: "0.1" })).toMatch(/between 0.25 and 168/);
    expect(scheduleFromDraft({ ...d, kind: "daily", time: "9am" })).toMatch(/HH:MM/);
    expect(scheduleFromDraft({ ...d, kind: "weekly", days: [] })).toMatch(/at least one day/);
    expect(scheduleFromDraft({ ...d, kind: "weekly", days: [4, 0] })).toMatchObject({ days: [0, 4] });
  });
});
