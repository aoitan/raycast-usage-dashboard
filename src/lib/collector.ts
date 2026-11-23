import { environment } from "@raycast/api";
import { execFile } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";

import { expandHome, readUsageCache } from "./cache";
import type { ServiceId, UsageStatusFile } from "../types";

const execFileAsync = promisify(execFile);

export interface RunCollectorOptions {
  cachePath: string;
  service?: ServiceId;
  timeoutSeconds?: number;
  collectorScriptPath?: string;
  codexWorkdir?: string;
}

export function resolveCollectorScriptPath(configuredPath?: string): string | null {
  const candidates: string[] = [];
  if (configuredPath?.trim()) {
    candidates.push(path.resolve(expandHome(configuredPath)));
  }

  candidates.push(path.join(environment.assetsPath, "collector", "collect_usage.py"));
  candidates.push(path.resolve(__dirname, "..", "..", "collector", "collect_usage.py"));
  candidates.push(path.resolve(process.cwd(), "collector", "collect_usage.py"));
  candidates.push(path.join(os.homedir(), "workspace", "raycast-usage-dashboard", "collector", "collect_usage.py"));

  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return null;
}

export function resolvePythonBinary(): string {
  const candidates = ["/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3"];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return "python3";
}

function resolveDefaultCodexWorkdir(configuredWorkdir?: string): string | undefined {
  if (configuredWorkdir?.trim()) {
    return expandHome(configuredWorkdir);
  }
  const cwd = process.cwd();
  if (
    cwd &&
    !cwd.includes(`${path.sep}.config${path.sep}raycast`) &&
    fs.existsSync(path.join(cwd, "collector", "collect_usage.py"))
  ) {
    return cwd;
  }
  const repoDir = path.join(os.homedir(), "workspace", "raycast-usage-dashboard");
  if (fs.existsSync(repoDir)) {
    return repoDir;
  }
  return os.homedir();
}

export async function runCollector(options: RunCollectorOptions): Promise<UsageStatusFile> {
  const scriptPath = resolveCollectorScriptPath(options.collectorScriptPath);
  if (!scriptPath) {
    throw new Error(
      "Collector スクリプト (collect_usage.py) が見つかりません。`npm run sync-collector` を実行するか Preference でパスを指定してください。",
    );
  }

  const pythonBin = resolvePythonBinary();
  const timeoutSec = Math.max(5, options.timeoutSeconds ?? 15);
  const args = [scriptPath, "--output", options.cachePath, "--timeout", String(timeoutSec), "--json"];

  if (options.service) {
    args.push("--service", options.service);
  }

  const codexWorkdir = resolveDefaultCodexWorkdir(options.codexWorkdir);
  if (codexWorkdir) {
    args.push("--codex-workdir", codexWorkdir);
  }

  const existingPath = process.env.PATH ?? "";
  const enrichedPath = [
    "/opt/homebrew/bin",
    "/usr/local/bin",
    path.join(os.homedir(), ".local", "bin"),
    path.join(os.homedir(), ".antigravity", "antigravity", "bin"),
    "/usr/bin",
    "/bin",
    existingPath,
  ]
    .filter(Boolean)
    .join(path.delimiter);

  const { stdout } = await execFileAsync(pythonBin, args, {
    timeout: (timeoutSec * 2 + 15) * 1000,
    maxBuffer: 4 * 1024 * 1024,
    env: {
      ...process.env,
      PATH: enrichedPath,
      PYTHONUNBUFFERED: "1",
    },
  });

  if (stdout.trim()) {
    try {
      const parsed = JSON.parse(stdout) as UsageStatusFile;
      if (parsed && Array.isArray(parsed.services)) {
        return parsed;
      }
    } catch {
      // Fall back to reading the written cache file below.
    }
  }

  const reread = readUsageCache(options.cachePath);
  if (reread.statusFile) {
    return reread.statusFile;
  }
  throw new Error(reread.parseError ?? "Collector の出力を読み込めませんでした。");
}
