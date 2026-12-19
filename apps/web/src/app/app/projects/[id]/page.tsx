import { Suspense } from "react";
import { GoalView } from "./goal-view";

export const instant = false;

async function Loader({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <GoalView id={id} />;
}

export default function GoalPage({ params }: PageProps<"/app/projects/[id]">) {
  return (
    <Suspense fallback={<p className="text-muted">Loading goal…</p>}>
      <Loader params={params} />
    </Suspense>
  );
}
