import { BackendStatus } from "./BackendStatus";

describe("BackendStatus", () => {
  it("shows that the backend is up", () => {
    cy.intercept("/api/health", { body: { status: "ok" } });
    cy.mount(<BackendStatus />);
    cy.contains("Backend: up").should("be.visible");
  });

  it("shows that the backend is down", () => {
    cy.intercept("/api/health", { statusCode: 500 });
    cy.mount(<BackendStatus />);
    cy.contains("Backend: down").should("be.visible");
  });
});
