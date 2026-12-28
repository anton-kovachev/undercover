export const COPILOT_ACTIVITY_EVENT = "undercover:copilot-activity";

export function notifyCopilotActivity(): void {
  window.dispatchEvent(new Event(COPILOT_ACTIVITY_EVENT));
}
