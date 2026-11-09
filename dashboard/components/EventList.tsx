import type { ClaimEvent } from "../lib/types";

export function EventList({ events }: Readonly<{ events: ClaimEvent[] }>) {
  if (events.length === 0) {
    return <p>No agent activity yet.</p>;
  }
  return (
    <ol className="events">
      {events.map((event) => (
        <li key={event.event_id} className={`event event-${event.kind}`}>
          <span className="event-kind">{event.kind.replaceAll("_", " ")}</span>
          <span className="event-message mono">{event.message}</span>
        </li>
      ))}
    </ol>
  );
}
