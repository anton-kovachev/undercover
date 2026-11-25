import { PageHeader } from "../../components/PageHeader";
import { ScoreboardView } from "../../components/ScoreboardView";

export default function ScoreboardPage() {
  return (
    <div>
      <PageHeader
        title="Scoreboard"
        description="How the agent compares with our handlers."
      />
      <ScoreboardView />
    </div>
  );
}
