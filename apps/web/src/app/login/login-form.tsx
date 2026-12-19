"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Button, Card, ErrorNote, Field } from "@/components/ui";
import { nexus } from "@/lib/api";

type Mode = "loading" | "login" | "bootstrap";

// Why single sign-on was refused (the server sends only a code; details are in the audit log).
const SSO_ERRORS: Record<string, string> = {
  no_account: "There is no NEXUS account for that identity. Ask a workspace owner to add you.",
  email_unverified: "Your identity provider didn't confirm your email address, so NEXUS can't match your account.",
  domain_not_allowed: "Accounts from that email domain can't use single sign-on here.",
  identity_conflict: "This NEXUS account is already linked to a different identity.",
  account_disabled: "This NEXUS account is disabled.",
  provider_denied: "The identity provider didn't complete the sign-in.",
  not_configured: "Single sign-on isn't set up on this server.",
};
export function ssoErrorMessage(code: string): string {
  return SSO_ERRORS[code] ?? "Single sign-on failed. Please try again; if it keeps failing, ask an owner to check the audit log.";
}

export function LoginForm() {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>("loading");
  const [tokenRequired, setTokenRequired] = useState(false);
  // A refused single sign-on comes back as /login?sso_error=<code>. Read once on the client; nothing
  // is rendered from it until the status check finishes, so server and client markup agree.
  const [error, setError] = useState<unknown>(() => {
    if (typeof window === "undefined") return null;
    const code = new URLSearchParams(window.location.search).get("sso_error");
    return code ? new Error(ssoErrorMessage(code)) : null;
  });
  const [busy, setBusy] = useState(false);
  const [sso, setSso] = useState<{ enabled: boolean; name: string } | null>(null);

  useEffect(() => {
    nexus.authProviders().then((p) => setSso(p.oidc)).catch(() => undefined);
  }, []);

  useEffect(() => {
    nexus
      .authStatus()
      .then((s) => {
        setTokenRequired(s.bootstrap_token_required);
        setMode(s.initialised ? "login" : "bootstrap");
      })
      .catch(() => {
        setError(new Error("Cannot reach the NEXUS API. Is the backend running?"));
        setMode("login");
      });
  }, []);

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const get = (k: string) => String(f.get(k) ?? "");
    setBusy(true);
    setError(null);
    try {
      if (mode === "bootstrap") {
        if (get("password") !== get("confirm")) throw new Error("Passwords do not match");
        await nexus.bootstrap({
          workspace_name: get("workspace"),
          display_name: get("name"),
          email: get("email"),
          password: get("password"),
          bootstrap_token: get("token") || undefined,
        });
      } else {
        await nexus.login(get("email"), get("password"));
      }
      router.replace("/app");
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  if (mode === "loading") return <p className="text-center text-muted">Checking NEXUS status…</p>;

  return (
    <Card title={mode === "bootstrap" ? "Create your workspace" : "Sign in"}>
      {mode === "bootstrap" && (
        <p className="mb-4 text-sm text-muted">
          No users exist yet. The first account becomes the workspace owner.
        </p>
      )}
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {mode === "bootstrap" && (
          <>
            <Field label="Workspace name" id="workspace" name="workspace" required maxLength={200} />
            <Field label="Your name" id="name" name="name" required maxLength={200} autoComplete="name" />
          </>
        )}
        <Field label="Email" id="email" name="email" type="email" required autoComplete="email" />
        <Field
          label="Password"
          id="password"
          name="password"
          type="password"
          required
          minLength={mode === "bootstrap" ? 12 : 1}
          autoComplete={mode === "bootstrap" ? "new-password" : "current-password"}
          hint={mode === "bootstrap" ? "At least 12 characters, mixed case and a digit." : undefined}
        />
        {mode === "bootstrap" && (
          <Field label="Confirm password" id="confirm" name="confirm" type="password" required autoComplete="new-password" />
        )}
        {mode === "bootstrap" && tokenRequired && (
          <Field label="Bootstrap token" id="token" name="token" type="password" required autoComplete="off" />
        )}
        <ErrorNote error={error} />
        <Button type="submit" disabled={busy}>
          {busy ? "Please wait…" : mode === "bootstrap" ? "Create workspace" : "Sign in"}
        </Button>
      </form>
      {mode === "login" && sso?.enabled && (
        <div className="mt-4 flex flex-col gap-2 border-t border-line pt-4">
          {/* A full navigation: the server redirects to the identity provider. */}
          <a href="/api/v1/auth/oidc/login"
            className="inline-flex items-center justify-center rounded-ctl border border-line px-4 py-2 text-sm font-medium text-fg hover:bg-surface-2">
            Sign in with {sso.name}
          </a>
        </div>
      )}
    </Card>
  );
}
