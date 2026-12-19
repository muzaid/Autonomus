"use client";

import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, nexus, type Me } from "@/lib/api";

type Ctx = { me: Me; reload: () => Promise<void>; can: (perm: string) => boolean };
const SessionContext = createContext<Ctx | null>(null);

export function useSession(): Ctx {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside <SessionProvider>");
  return ctx;
}

/** Loads the signed-in user from the API; redirects to /login when there is no valid session. */
export function SessionProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onError = useCallback(
    (e: unknown) => {
      if (e instanceof ApiError && e.status === 401) router.replace("/login");
      else setError(e instanceof Error ? e.message : "Unable to reach the NEXUS API");
    },
    [router],
  );

  const reload = useCallback(() => nexus.me().then(setMe, onError), [onError]);

  useEffect(() => {
    nexus.me().then(setMe, onError);
  }, [onError]);

  if (error)
    return (
      <div role="alert" className="grid min-h-screen place-items-center p-6 text-center text-danger">
        {error}
      </div>
    );
  if (!me)
    return (
      <div className="grid min-h-screen place-items-center text-muted" aria-busy="true">
        Loading NEXUS…
      </div>
    );
  return (
    <SessionContext.Provider value={{ me, reload, can: (p) => me.permissions.includes(p) }}>
      {children}
    </SessionContext.Provider>
  );
}
