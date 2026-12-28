import "@fontsource-variable/instrument-sans";
import "@fontsource/instrument-serif";
import "@fontsource-variable/jetbrains-mono";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { MainNav } from "../components/MainNav";
import { AuthGate } from "../components/AuthGate";
import { UserMenu } from "../components/UserMenu";
import { CopilotSidebar } from "../components/CopilotSidebar";
import { AuthProvider } from "../lib/auth";
import { THEME_INIT_SCRIPT } from "../lib/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: "UnderCover",
  description: "UnderCover Travel Insurance claims",
};

export default function RootLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body>
        <AuthProvider>
          <AuthGate>
            <header className="topbar">
              <Link className="brand" href="/">
                UnderCover
              </Link>
              <MainNav />
              <UserMenu />
            </header>
            <div className="dashboard-shell">
              <main className="dashboard-content">{children}</main>
              <CopilotSidebar />
            </div>
          </AuthGate>
        </AuthProvider>
      </body>
    </html>
  );
}
