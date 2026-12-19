"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, cx, formatTime } from "@/components/ui";
import { AGENT_LABELS, WorkStatus } from "@/components/work-ui";
import {
  integrationsApi,
  type Connector,
  type IntegrationState,
  type JsonSchemaProp,
} from "@/lib/api";
import { configDraft, configPayload, fieldKind, statusLabel } from "@/lib/integrations";

const CATEGORY_LABELS: Record<string, string> = {
  email: "Email",
  web_research: "Web research",
  developer: "Developer tools",
  messaging: "Messaging",
  calendar: "Calendar",
  file_storage: "File storage",
  project_management: "Project management",
  business: "Business systems",
};

const TIER_HINT: Record<string, string> = {
  T0: "read-only, runs automatically",
  T1: "reversible, runs automatically",
  T2: "each use needs approval",
  T3: "approval and password each time",
};

function ConfirmButton({ label, confirmLabel, onConfirm, busy }: {
  label: string; confirmLabel: string; onConfirm: () => void; busy: boolean;
}) {
  const [asking, setAsking] = useState(false);
  if (!asking) return <Button variant="danger" onClick={() => setAsking(true)} disabled={busy}>{label}</Button>;
  return (
    <span className="inline-flex items-center gap-2">
      <Button variant="danger" onClick={() => { setAsking(false); onConfirm(); }} disabled={busy}>{confirmLabel}</Button>
      <Button variant="ghost" onClick={() => setAsking(false)}>Keep</Button>
    </span>
  );
}

function ConfigInput({ id, name, prop, required, value, onChange }: {
  id: string; name: string; prop: JsonSchemaProp; required: boolean; value: string | boolean;
  onChange: (v: string | boolean) => void;
}) {
  const kind = fieldKind(prop);
  // Fields with a default always have a value, so only truly empty-able fields say "optional".
  const optional = !required && (prop.default === undefined || prop.default === null) && kind !== "boolean";
  const label = `${prop.title ?? name}${optional ? " (optional)" : ""}`;
  if (kind === "boolean") {
    return (
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-1" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
        <span>{label}{prop.description && <span className="block text-xs text-muted">{prop.description}</span>}</span>
      </label>
    );
  }
  if (kind === "select") {
    return (
      <div className="flex flex-col gap-1.5">
        <label htmlFor={id} className="text-sm text-muted">{label}</label>
        <select id={id} value={String(value)} onChange={(e) => onChange(e.target.value)}
          className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg focus:border-primary focus:outline-none">
          {optional && <option value="">—</option>}
          {(prop.enum ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        {prop.description && <p className="text-xs text-muted">{prop.description}</p>}
      </div>
    );
  }
  if (kind === "list") {
    return (
      <div className="flex flex-col gap-1.5">
        <label htmlFor={id} className="text-sm text-muted">{label}</label>
        <textarea id={id} rows={3} value={String(value)} onChange={(e) => onChange(e.target.value)}
          className="rounded-ctl border border-line bg-canvas px-3 py-2 font-mono text-sm text-fg focus:border-primary focus:outline-none" />
        <p className="text-xs text-muted">{prop.description ?? "One per line"}</p>
      </div>
    );
  }
  return (
    <Field id={id} label={label} hint={prop.description} value={String(value)} inputMode={kind === "number" ? "numeric" : undefined}
      onChange={(e) => onChange(e.target.value)} />
  );
}

function ConnectorCard({ conn, state, onChanged }: { conn: Connector; state: IntegrationState | undefined; onChanged: () => void }) {
  const { can } = useSession();
  const manage = can("integrations:manage");
  const fromApp = state?.source === "workspace";
  const [open, setOpen] = useState(false);
  const [config, setConfig] = useState<Record<string, string | boolean>>(() => configDraft(conn, fromApp ? state?.config : undefined));
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [scopes, setScopes] = useState<Set<string>>(() => new Set(fromApp ? state?.scopes : conn.scopes.filter((s) => s.risk_tier === "T0").map((s) => s.key)));
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  async function run(fn: () => Promise<unknown>, after?: (r: unknown) => void) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await fn();
      after?.(r);
      onChanged();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const label = statusLabel(state);
  const required = new Set(conn.config_schema.required ?? []);

  if (!conn.available) {
    return (
      <Card>
        <article aria-labelledby={`int-${conn.key}`} className="flex flex-col gap-2 opacity-80">
          <header className="flex items-start justify-between gap-3">
            <h3 id={`int-${conn.key}`} className="font-semibold">{conn.name}</h3>
            <WorkStatus status="not_available" />
          </header>
          <p className="text-sm text-muted">{conn.description}</p>
          <p className="text-xs text-muted">{conn.unavailable_reason}</p>
        </article>
      </Card>
    );
  }

  return (
    <Card>
      <article aria-labelledby={`int-${conn.key}`} className="flex flex-col gap-4">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 id={`int-${conn.key}`} className="font-semibold">{conn.name}</h3>
            <p className="mt-1 text-sm text-muted">{conn.description}</p>
          </div>
          <WorkStatus status={label} />
        </header>

        {state && state.status !== "not_configured" && (
          <dl className="grid gap-2 text-sm sm:grid-cols-2">
            {state.health_detail && <div className="sm:col-span-2"><dt className="sr-only">Health</dt><dd className="text-success">{state.health_detail}</dd></div>}
            {state.last_error && <div className="sm:col-span-2"><dt className="sr-only">Last error</dt><dd className="text-danger">{state.last_error}</dd></div>}
            {state.status === "configured" && <div className="sm:col-span-2"><dd className="text-warning">Saved but not tested. Agents can&apos;t use it until a connection test passes.</dd></div>}
            {fromApp && <div><dt className="text-xs text-muted uppercase">Last checked</dt><dd>{formatTime(state.last_checked_at)}</dd></div>}
            {state.secrets_set.length > 0 && <div><dt className="text-xs text-muted uppercase">Saved credentials</dt><dd>{state.secrets_set.join(", ")} (encrypted, never shown)</dd></div>}
          </dl>
        )}

        <div>
          <p className="text-xs text-muted uppercase">What agents can do with it</p>
          <ul className="mt-2 flex flex-col gap-1.5 text-sm">
            {conn.tools.map((t) => {
              const s = state?.tools.find((x) => x.name === t.name);
              const scope = conn.scopes.find((x) => x.key === t.scope);
              return (
                <li key={t.name} className="flex flex-wrap items-baseline gap-x-2">
                  <span className={cx("font-mono text-xs", s?.granted ? "text-fg" : "text-muted line-through")}>{t.name}</span>
                  <span className="text-xs text-muted">{scope?.label} · {t.risk_tier} ({TIER_HINT[t.risk_tier]})</span>
                  {s && s.agents.length > 0 && <span className="text-xs text-muted">· {s.agents.map((a) => AGENT_LABELS[a] ?? a).join(", ")}</span>}
                </li>
              );
            })}
          </ul>
        </div>

        <ErrorNote error={error} />
        {notice && (
          <p role="status" className={cx("rounded-ctl border px-3 py-2 text-sm", notice.ok ? "border-success/40 bg-success/10 text-success" : "border-danger/40 bg-danger/10 text-danger")}>
            {notice.text}
          </p>
        )}

        {manage && (
          <div className="flex flex-wrap gap-2 border-t border-line pt-3">
            <Button variant={state?.status === "not_configured" ? "primary" : "ghost"} onClick={() => setOpen((o) => !o)} aria-expanded={open}>
              {open ? "Close setup" : state?.status === "not_configured" || !fromApp ? "Set up" : "Edit setup"}
            </Button>
            {state && state.status !== "not_configured" && (
              <Button variant="ghost" disabled={busy} title={conn.test_note}
                onClick={() => run(() => integrationsApi.test(conn.key), (r) => {
                  const res = r as { ok: boolean; detail: string };
                  setNotice({ ok: res.ok, text: res.detail });
                })}>
                Test connection
              </Button>
            )}
            {fromApp && state?.enabled && (
              <Button variant="ghost" disabled={busy} onClick={() => run(() => integrationsApi.disable(conn.key))}>Turn off</Button>
            )}
            {fromApp && (
              <ConfirmButton label="Disconnect" confirmLabel="Delete credentials" busy={busy}
                onConfirm={() => run(() => integrationsApi.disconnect(conn.key))} />
            )}
          </div>
        )}
        {manage && state && state.status !== "not_configured" && <p className="-mt-2 text-xs text-muted">Test: {conn.test_note}</p>}

        {manage && fromApp && state && !state.enabled && (
          <div className="flex flex-wrap items-end gap-2 rounded-ctl border border-line p-3">
            <div className="min-w-60 flex-1">
              <Field id={`pw-enable-${conn.key}`} label="Password to turn it back on" type="password" autoComplete="current-password"
                value={password} onChange={(e) => setPassword(e.target.value)} />
            </div>
            <Button disabled={busy || !password} onClick={() => run(() => integrationsApi.enable(conn.key, password), () => setPassword(""))}>Turn on</Button>
          </div>
        )}

        {manage && open && (
          <form className="flex flex-col gap-4 rounded-ctl border border-line bg-canvas/40 p-4"
            onSubmit={(e) => {
              e.preventDefault();
              void run(() => integrationsApi.save(conn.key, {
                config: configPayload(conn, config), secrets, scopes: [...scopes].sort(), password,
              }), () => {
                setPassword("");
                setSecrets({});
                setOpen(false);
                setNotice({ ok: true, text: "Saved. Run a connection test before agents can use it." });
              });
            }}>
            {conn.setup_steps.length > 0 && (
              <ol className="list-decimal pl-5 text-sm text-muted">
                {conn.setup_steps.map((s) => <li key={s}>{s}</li>)}
              </ol>
            )}
            {conn.docs_url && (
              <a href={conn.docs_url} target="_blank" rel="noreferrer noopener" className="self-start text-sm text-primary underline">
                Provider documentation
              </a>
            )}
            {state?.source === "environment" && (
              <p className="text-sm text-warning">Currently set by the server environment. Saving here takes over for this workspace.</p>
            )}

            <div className="grid gap-3 md:grid-cols-2">
              {Object.entries(conn.config_schema.properties).map(([name, prop]) => (
                <ConfigInput key={name} id={`${conn.key}-${name}`} name={name} prop={prop} required={required.has(name)}
                  value={config[name] ?? ""} onChange={(v) => setConfig((c) => ({ ...c, [name]: v }))} />
              ))}
              {conn.secret_fields.map((f) => {
                const saved = fromApp && state?.secrets_set.includes(f.key);
                return (
                  <Field key={f.key} id={`${conn.key}-secret-${f.key}`} type="password" autoComplete="off"
                    label={`${f.label}${f.required ? "" : " (optional)"}`}
                    placeholder={saved ? "Saved — leave empty to keep" : ""}
                    hint={f.help} value={secrets[f.key] ?? ""}
                    onChange={(e) => setSecrets((s) => ({ ...s, [f.key]: e.target.value }))} />
                );
              })}
            </div>

            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-xs text-muted uppercase">Permissions for agents</legend>
              {conn.scopes.map((s) => (
                <label key={s.key} className="flex items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-1" checked={scopes.has(s.key)}
                    onChange={(e) => setScopes((cur) => {
                      const next = new Set(cur);
                      if (e.target.checked) next.add(s.key);
                      else next.delete(s.key);
                      return next;
                    })} />
                  <span>{s.label} <span className="text-xs text-muted">({s.risk_tier}: {TIER_HINT[s.risk_tier]})</span>
                    <span className="block text-xs text-muted">{s.description}</span></span>
                </label>
              ))}
            </fieldset>

            <Field id={`pw-${conn.key}`} label="Re-enter your password to save" type="password" autoComplete="current-password"
              value={password} onChange={(e) => setPassword(e.target.value)} />
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={busy || !password}>Save</Button>
              <Button type="button" variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            </div>
            <p className="text-xs text-muted">
              Credentials are encrypted before they are stored and are never shown again. Changing settings or credentials
              voids pending approvals for this connector, and it must pass a test again.
            </p>
          </form>
        )}
      </article>
    </Card>
  );
}

export default function IntegrationsView() {
  const { can } = useSession();
  const [catalog, setCatalog] = useState<Connector[] | null>(null);
  const [states, setStates] = useState<IntegrationState[]>([]);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(() => {
    Promise.all([integrationsApi.catalog(), integrationsApi.list()])
      .then(([c, s]) => {
        setCatalog(c);
        setStates(s);
        setError(null);
      })
      .catch(setError);
  }, []);
  useEffect(load, [load]);

  const groups = useMemo(() => {
    const out = new Map<string, Connector[]>();
    for (const c of catalog ?? []) out.set(c.category, [...(out.get(c.category) ?? []), c]);
    return [...out];
  }, [catalog]);
  const connected = states.filter((s) => s.status === "connected" && s.enabled).length;

  return (
    <div className="flex flex-col gap-6">
      <header>
        <h1 className="text-2xl font-semibold">Integrations</h1>
        <p className="mt-1 max-w-3xl text-sm text-muted">
          Connect outside services for agents to use. A connector works only after it is set up, passes a connection test
          and is given a permission. Anything visible to others, such as sending email or opening an issue, still needs an
          approval each time.
        </p>
        <p className="mt-2 text-sm">{connected} connected</p>
      </header>
      {!can("integrations:manage") && (
        <p className="rounded-ctl border border-line px-3 py-2 text-sm text-muted">Only workspace owners can set up integrations.</p>
      )}
      <ErrorNote error={error} />
      {catalog === null && !error && <p className="text-sm text-muted">Loading…</p>}
      {groups.map(([category, conns]) => (
        <section key={category} aria-label={CATEGORY_LABELS[category] ?? category} className="flex flex-col gap-3">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">{CATEGORY_LABELS[category] ?? category}</h2>
          <div className="grid gap-4 xl:grid-cols-2">
            {conns.map((c) => {
              const st = states.find((s) => s.connector === c.key);
              return <ConnectorCard key={`${c.key}-${st?.source ?? "none"}`} conn={c} state={st} onChanged={load} />;
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
