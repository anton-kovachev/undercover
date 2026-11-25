import { PageHeader } from "../../components/PageHeader";
import { ConfigurationView } from "../../components/ConfigurationView";

export default function ConfigurationPage() {
  return (
    <div>
      <PageHeader
        title="Configuration"
        description="Versions of the claim agent we have tried."
      />
      <ConfigurationView />
    </div>
  );
}
