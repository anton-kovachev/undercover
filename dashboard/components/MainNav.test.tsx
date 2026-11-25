import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MainNav } from "./MainNav";

const navigation = vi.hoisted(() => ({ pathname: "/" }));

vi.mock("next/navigation", () => ({ usePathname: () => navigation.pathname }));

afterEach(cleanup);

function current(): string[] {
  return screen
    .getAllByRole("link")
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent);
}

it("marks Claims current on the queue and on a claim", () => {
  navigation.pathname = "/";
  const { unmount } = render(<MainNav />);
  expect(current()).toEqual(["Claims"]);
  unmount();
  navigation.pathname = "/claims/CLM-1001";
  render(<MainNav />);
  expect(current()).toEqual(["Claims"]);
});

it("marks the page and its detail pages current", () => {
  navigation.pathname = "/scoreboard/EVL-1";
  render(<MainNav />);
  expect(current()).toEqual(["Scoreboard"]);
});
