#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const srcDir = path.join(rootDir, "collector");
const destDir = path.join(rootDir, "assets", "collector");

const files = ["__init__.py", "time_utils.py", "vt_screen.py", "parsers.py", "pty_runner.py", "collect_usage.py"];

fs.mkdirSync(destDir, { recursive: true });
for (const file of files) {
  const srcPath = path.join(srcDir, file);
  const destPath = path.join(destDir, file);
  fs.copyFileSync(srcPath, destPath);
  if (file === "collect_usage.py") {
    fs.chmodSync(destPath, 0o755);
  }
}

console.log(`Synced ${files.length} collector files to ${path.relative(rootDir, destDir)}`);
