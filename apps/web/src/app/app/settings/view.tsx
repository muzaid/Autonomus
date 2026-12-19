"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Button, Card, ErrorNote, Field, StatusBadge, formatTime } from "@/components/ui";
import { governance, nexus, type AuthSession, type KillSwitch, type User } from "@/lib/api";

function Profile() {
  const { me, reload } = useSession();
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function saveName(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const name = String(new FormData(e.currentTarget).get("display_name"));
    try {
      await nexus.updateMe({ display_name: name });
      await reload();
      setMsg("Profile saved.");
      setError(null);
    } catch (err) {
      setError(err);
    }
  }

  async function changePw(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      if (f.get("new") !== f.get("confirm")) throw new Error("New passwords do not match");
      await nexus.changePassword(String(f.get("current")), String(f.get("new")));
      form.reset();
      setMsg("Password changed. Your other sessions were signed out.");
      setError(null);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <Card title="Profile">
      <div className="grid gap-6 md:grid-cols-2">
        <form onSubmit={saveName} className="flex flex-col gap-3">
          <Field label="Display name" id="display_name" name="display_name" defaultValue={me.display_name} required />
          <Field label="Email" id="email" value={me.email} readOnly disabled />
          <Button type="submit" className="self-start">Save profile</Button>
        </form>
        <form onSubmit={changePw} className="flex flex-col gap-3">
          <Field label="Current password" id="current" name="current" type="password" required autoComplete="current-password" />
          <Field label="New password" id="new" name="new" type="password" required minLength={12} autoComplete="new-password" />
          <Field label="Confirm new password" id="confirm" name="confirm" type="password" required autoComplete="new-password" />
          <Button type="submit" variant="ghost" className="self-start">Change password</Button>
        </form>
      </div>
      {msg && <p role="status" className="mt-4 text-sm text-success">{msg}</p>}
      <div className="mt-4"><ErrorNote error={error} /></div>
    </Card>
  );
}

function Sessions() {
  const [sessions, setSessions] = useState<AuthSession[]>([]);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(() => nexus.sessions().then(setSessions).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <Card title="Active sessions">
      <ErrorNote error={error} />
      <ul className="divide-y divide-line text-sm">
        {sessions.map((s) => (
          <li key={s.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
            <div>
              <p>
                {s.user_agent?.slice(0, 80) ?? "Unknown client"}{" "}
                {s.current && <span className="ml-1 text-xs text-primary">(this session)</span>}
              </p>
              <p className="text-xs text-muted">
                {s.ip ?? "unknown IP"} · last used {formatTime(s.last_used_at)} · expires {formatTime(s.expires_at)}
              </p>
            </div>
            {!s.current && (
              <Button variant="danger" onClick={() => nexus.revokeSession(s.id).then(load).catch(setError)}>
                Revoke
              </Button>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function UsersAdmin() {
  const { me, can } = useSession();
  const [users, setUsers] = useState<User[]>([]);
  const [error, setError] = useState<unknown>(null);
  const load = useCallback(() => nexus.users().then((p) => setUsers(p.items)).catch(setError), []);
  useEffect(() => {
    void load();
  }, [load]);
  const manage = can("users:manage");

  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      await nexus.createUser({
        email: String(f.get("email")),
        display_name: String(f.get("name")),
        password: String(f.get("password")),
        role: String(f.get("role")),
      });
      form.reset();
      setError(null);
      await load();
    } catch (err) {
      setError(err);
    }
  }

  async function update(id: string, body: { role?: string; status?: string }) {
    try {
      await nexus.updateUser(id, body);
      setError(null);
      await load();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <Card title="Users & roles">
      <ErrorNote error={error} />
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Workspace users</caption>
          <thead className="text-xs text-muted uppercase">
            <tr>
              <th scope="col" className="py-2 pr-4">User</th>
              <th scope="col" className="py-2 pr-4">Role</th>
              <th scope="col" className="py-2 pr-4">Status</th>
              <th scope="col" className="py-2">Last sign-in</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {users.map((u) => (
              <tr key={u.id}>
                <td className="py-2 pr-4">
                  {u.display_name}
                  <span className="block text-xs text-muted">{u.email}</span>
                </td>
                <td className="py-2 pr-4">
                  {manage && u.id !== me.id ? (
                    <select
                      aria-label={`Role for ${u.email}`}
                      value={u.role}
                      onChange={(e) => update(u.id, { role: e.target.value })}
                      className="rounded-ctl border border-line bg-canvas px-2 py-1"
                    >
                      <option value="owner">Owner</option>
                      <option value="operator">Operator</option>
                      <option value="member">Member</option>
                    </select>
                  ) : (
                    <span className="capitalize">{u.role}</span>
                  )}
                </td>
                <td className="py-2 pr-4">
                  <div className="flex items-center gap-2">
                    <StatusBadge status={u.status} />
                    {manage && u.id !== me.id && (
                      <button
                        className="text-xs text-muted underline hover:text-fg"
                        onClick={() => update(u.id, { status: u.status === "active" ? "disabled" : "active" })}
                      >
                        {u.status === "active" ? "Disable" : "Enable"}
                      </button>
                    )}
                  </div>
                </td>
                <td className="py-2 text-xs text-muted">{formatTime(u.last_login_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {manage && (
        <form onSubmit={create} className="mt-6 grid gap-3 border-t border-line pt-4 md:grid-cols-5 md:items-end">
          <Field label="Email" id="new-email" name="email" type="email" required />
          <Field label="Name" id="new-name" name="name" required />
          <Field label="Initial password" id="new-password" name="password" type="password" required minLength={12} autoComplete="new-password" />
          <div className="flex flex-col gap-1.5">
            <label htmlFor="new-role" className="text-sm text-muted">Role</label>
            <select id="new-role" name="role" defaultValue="member" className="rounded-ctl border border-line bg-canvas px-3 py-2">
              <option value="member">Member</option>
              <option value="operator">Operator</option>
              <option value="owner">Owner</option>
            </select>
          </div>
          <Button type="submit">Add user</Button>
        </form>
      )}
    </Card>
  );
}

function KillSwitchCard() {
  const { can } = useSession();
  const [ks, setKs] = useState<KillSwitch | null>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    governance.killSwitch().then(setKs).catch(setError);
  }, []);
  async function toggle() {
    try {
      setKs(await governance.setKillSwitch(!ks?.active, reason || undefined));
      setReason("");
    } catch (err) {
      setError(err);
    }
  }
  return (
    <Card title="Emergency stop">
      <ErrorNote error={error} />
      {ks && (
        <div className="flex flex-col gap-3">
          <p className="text-sm">
            {ks.active ? (
              <span className="text-danger">All agent activity is paused since {formatTime(ks.since)} — {ks.reason}</span>
            ) : (
              "Agents are running normally. The kill switch stops new task leases and denies every tool call immediately."
            )}
          </p>
          {can("system:kill_switch") && (
            <div className="flex flex-wrap items-end gap-2">
              {!ks.active && (
                <label className="flex flex-col gap-1 text-sm text-muted">
                  Reason
                  <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500}
                    className="rounded-ctl border border-line bg-canvas px-3 py-2 text-fg" />
                </label>
              )}
              <Button variant={ks.active ? "primary" : "danger"} onClick={toggle}>
                {ks.active ? "Resume agents" : "Pause all agents"}
              </Button>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

export default function SettingsPage() {
  const { can } = useSession();
  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6">
      <h1 className="text-2xl font-semibold">Settings</h1>
      <KillSwitchCard />
      <Profile />
      <Sessions />
      {can("users:read") && <UsersAdmin />}
    </div>
  );
}
