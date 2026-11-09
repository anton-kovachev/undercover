import { spawn } from "node:child_process";

const [appEnv, ...command] = process.argv.slice(2);
const child = spawn(command.join(" "), {
  stdio: "inherit",
  shell: true,
  env: { ...process.env, APP_ENV: appEnv },
});
child.on("exit", (code) => process.exit(code ?? 1));
