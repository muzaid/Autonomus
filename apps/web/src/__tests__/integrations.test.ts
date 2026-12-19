import { describe, expect, it } from "vitest";
import type { Connector, IntegrationState } from "@/lib/api";
import { configDraft, configPayload, fieldKind, statusLabel } from "@/lib/integrations";

const conn = {
  key: "github",
  config_schema: {
    properties: {
      repositories: { type: "array", items: { type: "string" }, title: "Repositories" },
      api_base_url: { type: "string", default: "https://api.github.com" },
      port: { type: "integer", default: 587 },
      provider: { type: "string", enum: ["brave", "tavily", "searxng"] },
      base_url: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
      safe_search: { type: "boolean", default: true },
    },
    required: ["repositories", "provider"],
  },
} as unknown as Connector;

describe("integration form helpers", () => {
  it("maps schema types to inputs, including optional (anyOf) fields", () => {
    const p = conn.config_schema.properties;
    expect(fieldKind(p.repositories)).toBe("list");
    expect(fieldKind(p.port)).toBe("number");
    expect(fieldKind(p.provider)).toBe("select");
    expect(fieldKind(p.base_url)).toBe("text");
    expect(fieldKind(p.safe_search)).toBe("boolean");
  });

  it("round-trips saved settings and drops empty optional text", () => {
    const draft = configDraft(conn, { repositories: ["acme/web", "acme/api"], provider: "searxng" });
    expect(draft).toMatchObject({ repositories: "acme/web\nacme/api", api_base_url: "https://api.github.com", port: "587",
      provider: "searxng", base_url: "", safe_search: true });
    draft.repositories = " acme/web \n\nacme/api, acme/docs";
    expect(configPayload(conn, draft)).toEqual({
      repositories: ["acme/web", "acme/api", "acme/docs"], api_base_url: "https://api.github.com", port: 587,
      provider: "searxng", safe_search: true,
    });
  });

  it("shows turned off before connected, and not configured when absent", () => {
    const s = { source: "workspace", enabled: false, status: "connected" } as IntegrationState;
    expect(statusLabel(s)).toBe("turned_off");
    expect(statusLabel({ ...s, enabled: true })).toBe("connected");
    expect(statusLabel(undefined)).toBe("not_configured");
  });
});
