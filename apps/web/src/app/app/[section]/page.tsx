import { notFound } from "next/navigation";
import { PENDING_SECTIONS } from "@/lib/nav";

export const instant = false;

// Sections whose backend is not built yet. They render an explicit "not implemented" notice
// rather than decorative mock data.
export function generateStaticParams() {
  return PENDING_SECTIONS.map((s) => ({ section: s.slug }));
}

export default async function PendingSection({ params }: PageProps<"/app/[section]">) {
  const { section } = await params;
  const item = PENDING_SECTIONS.find((s) => s.slug === section);
  if (!item) notFound();
  return (
    <div className="mx-auto max-w-3xl">
      <h1 className="mb-2 text-2xl font-semibold">{item.label}</h1>
      <p className="mb-6 text-muted">{item.summary}</p>
      <div role="status" className="rounded-2xl border border-warning/40 bg-warning/10 p-5 text-sm">
        <p className="font-medium text-warning">Not implemented yet</p>
        <p className="mt-1 text-fg/90">
          This section is scheduled for build phase {item.phase}. No data is shown here until its backend exists and is
          tested — see <code>BUILD_STATUS.md</code> in the repository.
        </p>
      </div>
    </div>
  );
}
