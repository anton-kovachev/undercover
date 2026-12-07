import type { NextConfig } from "next";
import path from "node:path";

const backendUrl: string = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";
const isStaticExport = process.env.NEXT_OUTPUT === "export";

const config: NextConfig = {
  ...(isStaticExport ? { output: "export" as const } : {}),
  distDir: process.env.NEXT_DIST_DIR ?? ".next",
  turbopack: { root: path.join(import.meta.dirname, "..") },
  rewrites: isStaticExport
    ? undefined
    : () =>
        Promise.resolve([
          { source: "/api/:path*", destination: `${backendUrl}/api/:path*` },
        ]),
};

export default config;
