import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import RootLayout, { metadata } from "./layout";
import Home from "./page";

it("wraps pages in an English document", () => {
  const html: string = renderToStaticMarkup(
    <RootLayout>
      <p>Hello</p>
    </RootLayout>,
  );
  expect(html).toContain('<html lang="en">');
  expect(html).toContain("<p>Hello</p>");
  expect(metadata.title).toBe("UnderCover");
});

it("renders the home page", () => {
  const html: string = renderToStaticMarkup(<Home />);
  expect(html).toContain("UnderCover");
  expect(html).toContain("Backend: checking");
});
