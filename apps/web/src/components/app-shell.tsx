"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Suspense, useCallback, useEffect, useState, type ReactNode } from "react";
import { governance, nexus, type Health } from "@/lib/api";
import { NAV } from "@/lib/nav";
import { useLiveEvents } from "@/lib/realtime";
import { useSession } from "./session";
import { cx, StatusBadge } from "./ui";

type Toast = { id: string; text: string };

/** Pending-approval count (badge + tab title) and a toast whenever a new approval is requested. */
function useApprovalNotices(enabled: boolean) {
  const [pending, setPending] = useState(0);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const refresh = useCallback(() => {
    if (enabled) governance.approvals().then((p) => setPending(p.total)).catch(() => undefined);
  }, [enabled]);
  useEffect(() => {
    refresh();
  }, [refresh]);
  useLiveEvents(
    useCallback(
      (e) => {
        if (e.type !== "approval" || !enabled) return;
        refresh();
        if (e.status === "pending") {
          setToasts((t) => [...t.filter((x) => x.id !== e.id), { id: e.id, text: `${e.risk_tier} approval needed: ${e.summary}` }].slice(-3));
          setTimeout(() => setToasts((t) => t.filter((x) => x.id !== e.id)), 12000);
        }
      },
      [enabled, refresh],
    ),
  );
  useEffect(() => {
    document.title = pending ? `(${pending}) NEXUS AI` : "NEXUS AI";
  }, [pending]);
  return { pending, toasts, dismiss: (id: string) => setToasts((t) => t.filter((x) => x.id !== id)) };
}

function NavLinks({ onNavigate, badges }: { onNavigate?: () => void; badges: Record<string, number> }) {
  const pathname = usePathname();
  return (
    <ul className="flex flex-col gap-0.5">
      {NAV.map((item) => {
        const active = item.href === "/app" ? pathname === "/app" : pathname.startsWith(item.href);
        return (
          <li key={item.slug}>
            <Link
              href={item.href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              className={cx(
                "flex items-center justify-between rounded-ctl px-3 py-2 text-sm transition-colors duration-150",
                active ? "bg-primary/15 text-primary" : "text-muted hover:bg-surface-2 hover:text-fg",
              )}
            >
              {item.label}
              {badges[item.slug] > 0 && (
                <span className="rounded-full bg-warning px-1.5 text-[11px] font-semibold text-slate-950" aria-label={`${badges[item.slug]} pending`}>
                  {badges[item.slug]}
                </span>
              )}
              {item.phase && (
                <span className="text-[10px] tracking-wide text-muted/70 uppercase" title="Not yet implemented">
                  soon
                </span>
              )}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

function StatusBar() {
  const [health, setHealth] = useState<Health | null>(null);
  const [down, setDown] = useState(false);
  useEffect(() => {
    let alive = true;
    const tick = () =>
      nexus
        .health()
        .then((h) => alive && (setHealth(h), setDown(false)))
        .catch(() => alive && setDown(true));
    tick();
    const id = setInterval(tick, 30_000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);
  return (
    <footer className="flex flex-wrap items-center gap-3 border-t border-line bg-surface px-4 py-2 text-xs text-muted">
      <span>System:</span>
      {down ? <StatusBadge status="down" /> : health ? <StatusBadge status={health.status} /> : "checking…"}
      {health &&
        Object.entries(health.components).map(([k, v]) => (
          <span key={k} className="flex items-center gap-1">
            {k} <StatusBadge status={v.status} />
          </span>
        ))}
      {health && <span className="ml-auto">v{health.version}</span>}
    </footer>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const { me, can } = useSession();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const notices = useApprovalNotices(can("approvals:read"));

  async function signOut() {
    try {
      await nexus.logout();
    } finally {
      router.replace("/login");
    }
  }

  return (
    <div className="flex min-h-screen flex-col">
      <header className="flex items-center gap-3 border-b border-line bg-surface px-4 py-3">
        <button
          className="rounded-ctl border border-line px-2 py-1 text-sm lg:hidden"
          aria-expanded={open}
          aria-controls="main-nav"
          onClick={() => setOpen((o) => !o)}
        >
          Menu
        </button>
        <Link href="/app" className="flex items-center gap-2 font-semibold tracking-[0.2em]">
          <span aria-hidden className="h-2.5 w-2.5 rounded-full bg-primary shadow-[0_0_12px_var(--primary)]" />
          NEXUS
        </Link>
        <span className="hidden rounded-full border border-line px-2.5 py-0.5 text-xs text-muted sm:inline">
          {me.workspace.name}
        </span>
        <div className="ml-auto flex items-center gap-3 text-sm">
          <span className="hidden text-muted sm:inline">
            {me.display_name} · <span className="capitalize">{me.role}</span>
          </span>
          <button onClick={signOut} className="rounded-ctl border border-line px-3 py-1.5 hover:bg-surface-2">
            Sign out
          </button>
        </div>
      </header>
      <div className="flex flex-1">
        <nav
          id="main-nav"
          aria-label="Main"
          className={cx(
            "w-60 shrink-0 border-r border-line bg-surface p-3",
            open ? "fixed inset-y-0 left-0 z-20 mt-[57px] block overflow-y-auto" : "hidden lg:block",
          )}
        >
          <Suspense fallback={null}>
            <NavLinks onNavigate={() => setOpen(false)} badges={{ approvals: notices.pending }} />
          </Suspense>
        </nav>
        <main id="content" className="min-w-0 flex-1 p-4 sm:p-6 lg:p-8">
          {children}
        </main>
      </div>
      <StatusBar />
      <div className="pointer-events-none fixed right-4 bottom-14 z-30 flex w-80 flex-col gap-2" aria-live="assertive">
        {notices.toasts.map((t) => (
          <div key={t.id} role="alert" className="pointer-events-auto rounded-ctl border border-warning/50 bg-surface p-3 text-sm shadow-lg">
            <p>{t.text}</p>
            <div className="mt-2 flex gap-3 text-xs">
              <Link href="/app/approvals" className="text-primary underline" onClick={() => notices.dismiss(t.id)}>Review now</Link>
              <button className="text-muted underline" onClick={() => notices.dismiss(t.id)}>Dismiss</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
