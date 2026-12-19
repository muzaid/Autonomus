import { describe, expect, it } from "vitest";
import { changeTone, formatKpiValue, formatMoney, sparkline } from "@/lib/business";

describe("business formatting", () => {
  it("keeps currencies separate and never converts", () => {
    expect(formatMoney({ USD: 12500.4, EUR: 3000 })).toBe("3,000 EUR · 12,500 USD");
    expect(formatMoney({})).toBe("—");
  });

  it("formats KPI values with their unit", () => {
    expect(formatKpiValue({ unit: "%" }, 4.567)).toBe("4.57%");
    expect(formatKpiValue({ unit: "USD" }, 12000)).toBe("12,000 USD");
    expect(formatKpiValue({ unit: "" }, null)).toBe("—");
  });

  it("judges a change by the KPI's direction", () => {
    expect(changeTone("up", 5)).toBe("good");
    expect(changeTone("down", 5)).toBe("bad");
    expect(changeTone("down", -1)).toBe("good");
    expect(changeTone("up", null)).toBe("flat");
  });

  it("draws a trend line inside its box, highest value at the top", () => {
    const pts = sparkline([1, 3, 2], 100, 20, 0).split(" ").map((p) => p.split(",").map(Number));
    expect(pts).toEqual([[0, 20], [50, 0], [100, 10]]);
    expect(sparkline([5])).toBe("");
  });
});
