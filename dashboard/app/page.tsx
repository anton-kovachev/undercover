import { BackendStatus } from "../components/BackendStatus";
import { QueueView } from "../components/QueueView";

export default function Home() {
  return (
    <div>
      <h1>Claims queue</h1>
      <p className="tagline">Every claim, and where it stands.</p>
      <QueueView />
      <BackendStatus />
    </div>
  );
}
