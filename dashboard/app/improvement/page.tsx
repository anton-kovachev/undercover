import { PageHeader } from "../../components/PageHeader";
import { ImprovementView } from "../../components/ImprovementView";

export default function ImprovementPage() {
  return (
    <div>
      <PageHeader
        title="Improvement"
        description="Review proposed changes and track durable improvement rounds."
      />
      <ImprovementView />
    </div>
  );
}
