import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, setFetch } from "@/lib/api";

const json = (status: number, body: unknown) =>
  new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

afterEach(() => setFetch((...a) => fetch(...a)));

describe("api client", () => {
  it("sends the CSRF header and same-origin credentials", async () => {
    const f = vi.fn().mockResolvedValue(json(200, { ok: true }));
    setFetch(f);
    await api("/api/v1/users/me", { method: "PATCH", body: "{}" });
    const [, init] = f.mock.calls[0];
    expect(new Headers(init.headers).get("X-Requested-With")).toBe("nexus");
    expect(init.credentials).toBe("same-origin");
  });

  it("refreshes once on 401 and retries the request", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json(401, { error: { code: "unauthorized", message: "expired" } }))
      .mockResolvedValueOnce(json(200, {}))
      .mockResolvedValueOnce(json(200, { id: "u1" }));
    setFetch(f);
    await expect(api<{ id: string }>("/api/v1/users/me")).resolves.toEqual({ id: "u1" });
    expect(f.mock.calls.map((c) => c[0])).toEqual(["/api/v1/users/me", "/api/v1/auth/refresh", "/api/v1/users/me"]);
  });

  it("never resends a rejected re-entered password", async () => {
    const f = vi.fn().mockResolvedValue(json(401, { error: { code: "reauth_failed", message: "Re-enter your password" } }));
    setFetch(f);
    const err = await api("/api/v1/integrations/github", { method: "PUT", body: "{}" }).catch((e) => e);
    expect(err).toMatchObject({ status: 401, code: "reauth_failed" });
    expect(f).toHaveBeenCalledTimes(1);
  });

  it("surfaces the API error envelope", async () => {
    setFetch(vi.fn().mockResolvedValue(json(403, { error: { code: "forbidden", message: "nope", details: { missing: ["x"] } } })));
    const err = await api("/api/v1/audit/events").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 403, code: "forbidden", message: "nope" });
  });
});
