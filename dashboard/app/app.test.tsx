import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";
import ClaimPage from "./claims/[id]/page";
import InstructionsPage from "./instructions/page";
import RootLayout, { metadata } from "./layout";
import Home from "./page";

vi.mock("next/navigation", () => ({ usePathname: () => "/" }));

it("wraps pages in an English document with navigation", () => {
  const html: string = renderToStaticMarkup(
    <RootLayout>
      <p>Hello</p>
    </RootLayout>,
  );
  expect(html).toContain('<html lang="en"');
  expect(html).toContain('aria-current="page"');
  expect(html).toContain("<p>Hello</p>");
  expect(html).toContain("Agent instructions");
  expect(metadata.title).toBe("UnderCover");
});

it("renders the queue page", () => {
  const html: string = renderToStaticMarkup(<Home />);
  expect(html).toContain("Claims queue");
  expect(html).toContain("Backend: checking");
});

it("renders the instructions page", () => {
  const html: string = renderToStaticMarkup(<InstructionsPage />);
  expect(html).toContain("They are read only");
});

it("renders the claim page for the id in the address", async () => {
  const page = await ClaimPage({ params: Promise.resolve({ id: "CLM-1001" }) });
  expect(renderToStaticMarkup(page)).toContain("Loading claim");
});
