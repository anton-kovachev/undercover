import { PageHeader } from "../../components/PageHeader";
import { InstructionsView } from "../../components/InstructionsView";

export default function InstructionsPage() {
  return (
    <div>
      <PageHeader
        title="Agent instructions"
        description="These are the instructions the UnderCover Agent follows. They are read only."
      />
      <InstructionsView />
    </div>
  );
}
