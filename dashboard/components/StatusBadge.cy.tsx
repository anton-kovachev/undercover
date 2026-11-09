import { StatusBadge } from "./StatusBadge";

describe("StatusBadge", () => {
  it("shows a plain label for each status", () => {
    cy.mount(<StatusBadge status="waiting_for_sign_off" />);
    cy.contains("Waiting for sign-off").should("be.visible");
  });
});
