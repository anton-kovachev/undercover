import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "jsdom",
    include: ["**/*.test.{ts,tsx}"],
    exclude: ["node_modules/**", ".next/**", ".next-e2e/**"],
    coverage: {
      include: ["app/**/*.{ts,tsx}", "components/**", "lib/**"],
      exclude: ["**/*.test.*", "**/*.cy.tsx"],
      thresholds: { statements: 80 },
    },
  },
});
