"use client";

import { api } from "../lib/api";
import { useFetch } from "../lib/useFetch";

export function InstructionsView() {
  const { data, error } = useFetch(api.getInstructions);
  if (error) {
    return <p role="alert">Could not load the instructions: {error}</p>;
  }
  if (!data) {
    return <p>Loading instructions</p>;
  }
  return (
    <div className="panel">
      <pre className="instructions">{data.text}</pre>
    </div>
  );
}
