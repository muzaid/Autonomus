// Helpers for the Integrations page: turn a connector's JSON schema into form fields and back.

import type { Connector, IntegrationState, JsonSchemaProp } from "@/lib/api";

export type FieldKind = "text" | "number" | "boolean" | "select" | "list";

/** Pydantic optional fields arrive as anyOf [{type}, {type: "null"}]. */
function baseType(p: JsonSchemaProp): string | undefined {
  return p.type ?? p.anyOf?.find((a) => a.type && a.type !== "null")?.type;
}

export function fieldKind(p: JsonSchemaProp): FieldKind {
  if (p.enum?.length) return "select";
  const t = baseType(p);
  if (t === "boolean") return "boolean";
  if (t === "integer" || t === "number") return "number";
  if (t === "array") return "list";
  return "text";
}

/** Form values (strings and booleans) from saved settings, falling back to schema defaults. */
export function configDraft(conn: Connector, saved?: Record<string, unknown>): Record<string, string | boolean> {
  const out: Record<string, string | boolean> = {};
  for (const [name, prop] of Object.entries(conn.config_schema.properties)) {
    const v = saved?.[name] ?? prop.default;
    const kind = fieldKind(prop);
    if (kind === "boolean") out[name] = v === true;
    else if (kind === "list") out[name] = Array.isArray(v) ? v.join("\n") : "";
    else if (kind === "select") out[name] = v == null ? (prop.enum?.[0] ?? "") : String(v);
    else out[name] = v == null ? "" : String(v);
  }
  return out;
}

/** Settings for the API: lists split by line, numbers parsed, empty optional text omitted. */
export function configPayload(conn: Connector, draft: Record<string, string | boolean>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, prop] of Object.entries(conn.config_schema.properties)) {
    const v = draft[name];
    const kind = fieldKind(prop);
    if (kind === "boolean") out[name] = v === true;
    else if (kind === "list") out[name] = String(v ?? "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
    else if (kind === "number") {
      if (String(v ?? "").trim() !== "") out[name] = Number(v);
    } else if (String(v ?? "").trim() !== "") out[name] = String(v).trim();
  }
  return out;
}

/** One status word for the card: off and failing states win over "connected". */
export function statusLabel(s: IntegrationState | undefined): string {
  if (!s) return "not_configured";
  if (s.source === "workspace" && !s.enabled) return "turned_off";
  return s.status;
}
