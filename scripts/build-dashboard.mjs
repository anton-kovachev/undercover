import { readFile } from "node:fs/promises";
import { spawn } from "node:child_process";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");
const envFile = path.join(root, ".env");

try {
  const contents = await readFile(envFile, "utf8");
  for (const line of contents.split(/\r?\n/u)) {
    const equals = line.indexOf("=");
    const name = equals < 0 ? "" : line.slice(0, equals).trim();
    if (name && /^\w+$/u.test(name) && process.env[name] === undefined) {
      const value = line.slice(equals + 1).trim();
      process.env[name] =
        value.length >= 2 &&
        ((value.startsWith('"') && value.endsWith('"')) ||
          (value.startsWith("'") && value.endsWith("'")))
          ? value.slice(1, -1)
          : value;
    }
  }
} catch (error) {
  if (error.code !== "ENOENT") throw error;
}

process.env.NEXT_OUTPUT = "export";
const child = spawn(
  process.execPath,
  [
    path.join(root, "node_modules", "next", "dist", "bin", "next"),
    "build",
    "dashboard",
  ],
  { cwd: root, env: process.env, stdio: "inherit" },
);
child.on("exit", (code, signal) => {
  if (signal) process.kill(process.pid, signal);
  process.exit(code ?? 1);
});
