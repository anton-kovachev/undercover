import { queue } from "../test-data/fixtures";
import { ClaimTable } from "./ClaimTable";

describe("ClaimTable", () => {
  it("lists each claim with money formatted as dollars", () => {
    cy.mount(<ClaimTable claims={queue} />);
    cy.get("tbody tr").should("have.length", 4);
    cy.contains("$1,250.00").should("be.visible");
    cy.contains("$3,750.00").should("be.visible");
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
    cy.mount(<ClaimTable claims={[]} />);
    cy.contains("No claims with this status.").should("be.visible");
  });
});
