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
});
