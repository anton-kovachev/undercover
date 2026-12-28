import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { CopilotMarkdown } from "./CopilotMarkdown";

afterEach(cleanup);

it("renders common markdown and turns claim IDs into internal links", () => {
  render(
    <CopilotMarkdown
      content={"**Ready.** See CLM-1001.\n\n- First item\n- `amount`"}
    />,
  );

  expect(screen.getByText("Ready.").tagName).toBe("STRONG");
  expect(
    screen.getByRole("link", { name: "CLM-1001" }).getAttribute("href"),
  ).toBe("/claims/CLM-1001");
  expect(screen.getByRole("list").tagName).toBe("UL");
  expect(screen.getByText("amount").tagName).toBe("CODE");
});

it("keeps raw HTML as text and rejects scriptable markdown links", () => {
  const { container } = render(
    <CopilotMarkdown
      content={"<img src=x onerror=alert(1)> [run](javascript:alert(1))"}
    />,
  );

  expect(container.querySelector("img")).toBeNull();
  expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeDefined();
  expect(screen.queryByRole("link", { name: "run" })).toBeNull();
  expect(container.textContent).toContain("run");
});
