import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ErrorNote, Field, StatusBadge } from "@/components/ui";
import { NAV, PENDING_SECTIONS } from "@/lib/nav";

describe("ui primitives", () => {
  it("renders status text, not colour alone", () => {
    render(<StatusBadge status="not_configured" />);
    expect(screen.getByText("not configured")).toBeInTheDocument();
  });
  it("associates labels with inputs", () => {
    render(<Field label="Email" id="email" />);
    expect(screen.getByLabelText("Email")).toBeInTheDocument();
  });
  it("announces errors", () => {
    render(<ErrorNote error={new Error("Boom")} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Boom");
  });
});

describe("navigation", () => {
  it("has the 15 required sections and marks unbuilt ones", () => {
    expect(NAV).toHaveLength(15);
    expect(NAV.find((n) => n.slug === "approvals")?.phase).toBeUndefined();
    expect(NAV.find((n) => n.slug === "voice")?.phase).toBeUndefined();
    expect(NAV.find((n) => n.slug === "chat")?.phase).toBeUndefined();
    expect(NAV.find((n) => n.slug === "knowledge")?.phase).toBeUndefined();
    expect(PENDING_SECTIONS.every((s) => s.phase)).toBe(true);
  });
});
