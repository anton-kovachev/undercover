import { defineConfig } from "cypress";

export default defineConfig({
  component: {
    devServer: { framework: "next", bundler: "webpack" },
    specPattern: "**/*.cy.tsx",
    supportFile: "cypress/support/component.ts",
    indexHtmlFile: "cypress/support/component-index.html",
  },
  video: false,
  screenshotOnRunFailure: false,
});
