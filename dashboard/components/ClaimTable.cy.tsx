import { customerIdentities, queue } from "../test-data/fixtures";
import { ClaimTable } from "./ClaimTable";

describe("ClaimTable", () => {
  it("lists each claim with money formatted as dollars", () => {
    cy.mount(
      <ClaimTable
        claims={queue}
        identities={customerIdentities}
        identityError={null}
      />,
    );
    cy.get("tbody tr").should("have.length", 4);
    cy.contains("$1,250.00").should("be.visible");
    cy.contains("$3,750.00").should("be.visible");
    cy.contains("tr", "CLM-1001")
      .should("contain", "Maya Patel")
      .and("contain", "CUS-3001");
    cy.contains("tr", "CLM-1004")
      .should("contain", "Name unavailable")
      .and("contain", "CUS-3004");
    cy.contains("[data-status='error']", "Error").should(
      "have.attr",
      "title",
      "The inference provider timed out.",
    );
    cy.contains("a", "CLM-1003").should(
      "have.attr",
      "href",
      "/claims/CLM-1003",
    );
  });

  it("says so when there are no claims", () => {
    cy.mount(<ClaimTable claims={[]} identities={[]} identityError={null} />);
    cy.contains("No claims with this status.").should("be.visible");
  });
});
