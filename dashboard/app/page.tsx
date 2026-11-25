import { BackendStatus } from "../components/BackendStatus";
import { PageHeader } from "../components/PageHeader";
import { QueueView } from "../components/QueueView";

export default function Home() {
  return (
    <div>
      <PageHeader
        title="Claims queue"
        description="Every claim, and where it stands."
      />
      <QueueView />
      <BackendStatus />
    </div>
  );
}
