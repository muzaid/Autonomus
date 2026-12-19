"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Button, Card, ErrorNote, Field } from "@/components/ui";
import { nexus } from "@/lib/api";

type Mode = "loading" | "login" | "bootstrap";

export function LoginForm() {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>("loading");
  const [tokenRequired, setTokenRequired] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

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
    </Card>
  );
}
