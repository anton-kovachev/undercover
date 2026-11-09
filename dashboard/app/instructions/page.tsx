import { InstructionsView } from "../../components/InstructionsView";

export default function InstructionsPage() {
  return (
    <div>
      <h1>Agent instructions</h1>
      <p>
        These are the instructions the UnderCover Agent follows. They are read
        only.
      </p>
      <InstructionsView />
    </div>
  );
}
