import { fullClaim, waitingClaim } from "../test-data/fixtures";
import { EventList } from "./EventList";

describe("EventList", () => {
  it("shows each step in order", () => {
    cy.mount(<EventList events={fullClaim(waitingClaim).events} />);
    cy.contains("tool call").should("be.visible");
    cy.contains("get_claim({})").should("be.visible");
  });

  it("says so when the agent has not acted", () => {
    cy.mount(<EventList events={[]} />);
    cy.contains("No agent activity yet.").should("be.visible");
  });

  it("distinguishes a memory failure from an empty search", () => {
    const event = fullClaim(waitingClaim).events[0];
    cy.mount(
      <EventList
        events={[
          {
            ...event,
            kind: "memory_warning",
            message: "Earlier claimed-item search failed: unavailable",
          },
          {
            ...event,
            event_id: 2,
            kind: "memory_search",
            message: "Earlier claimed-item search found 0 approximate matches.",
          },
        ]}
      />,
    );
    cy.contains("memory warning").should("be.visible");
    cy.contains("Earlier claimed-item search failed: unavailable").should(
      "be.visible",
    );
    cy.contains("memory search").should("be.visible");
    cy.contains(
      "Earlier claimed-item search found 0 approximate matches.",
    ).should("be.visible");
  });
});
