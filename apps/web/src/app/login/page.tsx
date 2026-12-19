import { LoginForm } from "./login-form";

export const metadata = { title: "Sign in · NEXUS AI" };

export default function LoginPage() {
  return (
    <main className="grid min-h-screen place-items-center p-6">
      <div className="w-full max-w-md">
        <div className="mb-8 text-center">
          <div className="mb-3 flex items-center justify-center gap-2 text-2xl font-semibold tracking-[0.3em]">
            <span aria-hidden className="h-3 w-3 rounded-full bg-primary shadow-[0_0_16px_var(--primary)]" />
            NEXUS
          </div>
          <p className="text-sm text-muted">Autonomous within the permissions you grant.</p>
        </div>
        <LoginForm />
      </div>
    </main>
  );
}
