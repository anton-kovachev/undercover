import { CopilotSidebar } from "./CopilotSidebar";

describe("CopilotSidebar", () => {
  beforeEach(() => {
    window.localStorage.clear();
    cy.intercept("GET", "/api/copilot/identity", {
      body: {
        handler_id: "HND-1",
        name: "Dana Whitfield",
        can_approve_over_limit: true,
      },
    });
    cy.intercept("GET", "/api/copilot/conversations", { body: [] });
  });

  it("greets the verified handler and remembers the collapsed state", () => {
    cy.mount(<CopilotSidebar />);
    cy.contains("Hello, Dana.").should("be.visible");
    cy.contains("Signed in as Dana Whitfield").should("be.visible");
    cy.get('button[aria-label="Collapse Copilot"]').click();
    cy.window()
      .its("localStorage")
      .invoke("getItem", "undercover.copilot.open")
      .should("equal", "false");
    cy.get('button[aria-label="Open Copilot"]').should("be.visible");
  });

  it("shows suggested questions for a new conversation", () => {
    cy.mount(<CopilotSidebar />);
    cy.contains("button", "What needs me today?").should("be.visible");
    cy.contains("button", "Show the latest dispatch.").should("be.visible");
    cy.contains("button", "How are we doing against our goals?").should(
      "be.visible",
    );
  });
});
