import { AppShell } from "@/components/app-shell";
import { SessionProvider } from "@/components/session";
import { LiveEventsProvider } from "@/lib/realtime";

export default function AppLayout({ children }: LayoutProps<"/app">) {
  return (
    <SessionProvider>
      <LiveEventsProvider>
        <AppShell>{children}</AppShell>
      </LiveEventsProvider>
    </SessionProvider>
  );
}
