import "@fontsource-variable/instrument-sans";
import "@fontsource/instrument-serif";
import "@fontsource-variable/jetbrains-mono";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "UnderCover",
  description: "UnderCover Travel Insurance claims",
};

export default function RootLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <Link className="brand" href="/">
            UnderCover
          </Link>
          <nav>
            <Link href="/">Claims</Link>
            <Link href="/instructions">Agent instructions</Link>
          </nav>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
