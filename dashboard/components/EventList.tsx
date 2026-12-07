import type { ClaimEvent } from "../lib/types";

export function EventList({ events }: Readonly<{ events: ClaimEvent[] }>) {
  if (events.length === 0) {
    return <p>No agent activity yet.</p>;
  }
  return (
    <ol className="events">
      {events.map((event) =>
        event.kind === "agent_reasoning" ? (
          <li key={event.event_id} className="event event-agent_reasoning">
            <span className="event-kind">reasoning</span>
            <details className="event-reasoning">
              <summary>Show reasoning</summary>
              <span className="event-message mono">{event.message}</span>
            </details>
          </li>
        ) : (
          <li key={event.event_id} className={`event event-${event.kind}`}>
            <span className="event-kind">
              {event.kind.replaceAll("_", " ")}
            </span>
            <span className="event-message mono">{event.message}</span>
          </li>
        ),
      )}
    </ol>
  );
}
