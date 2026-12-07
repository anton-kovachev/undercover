export type StatusTone = "good" | "active" | "pending" | "bad" | "neutral";

const TONES: Record<string, StatusTone> = {
  completed: "good",
  finished: "good",
  current: "good",
  running: "active",
  evaluating: "active",
  planned: "pending",
  waiting_for_change_approval: "pending",
  waiting_for_recipe_approval: "pending",
  stopped: "bad",
  error: "bad",
  archived: "neutral",
};

export function StatusLabel({ status }: Readonly<{ status: string }>) {
  const tone: StatusTone = TONES[status] ?? "neutral";
  return (
    <span className={`badge badge-${tone}`}>{status.replaceAll("_", " ")}</span>
  );
}
