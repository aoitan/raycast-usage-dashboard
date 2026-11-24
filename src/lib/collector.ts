import { environment } from "@raycast/api";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { expandHome, readUsageCache } from "./cache";
import type { ServiceId, UsageStatusFile } from "../types";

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

function execCollectorWithGracefulKill(
  pythonBin: string,
  args: string[],
  env: NodeJS.ProcessEnv,
  timeoutMs: number,
  maxBytes: number = 4 * 1024 * 1024,
): Promise<{ stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn(pythonBin, args, { env, stdio: ["ignore", "pipe", "pipe"] });
    const stdoutChunks: Buffer[] = [];
    const stderrChunks: Buffer[] = [];
    let totalBytes = 0;
    let settled = false;
    let timedOut = false;
    let killEscalationTimer: NodeJS.Timeout | null = null;

    const cleanupTimers = () => {
      clearTimeout(timeoutTimer);
      if (killEscalationTimer) {
        clearTimeout(killEscalationTimer);
        killEscalationTimer = null;
      }
    };

    const failWith = (err: Error) => {
      if (settled) {
        return;
      }
      settled = true;
      cleanupTimers();
      reject(err);
    };

    const timeoutTimer = setTimeout(() => {
      timedOut = true;
      try {
        child.kill("SIGTERM");
      } catch {
        // Ignore if already exited.
      }
      killEscalationTimer = setTimeout(() => {
        try {
          child.kill("SIGKILL");
        } catch {
          // Ignore if already exited.
        }
      }, 1500);
    }, timeoutMs);

    child.stdout.on("data", (chunk: Buffer) => {
      totalBytes += chunk.length;
      if (totalBytes > maxBytes) {
        try {
          child.kill("SIGTERM");
        } catch {
          // Ignore.
        }
        failWith(new Error("Collector stdout exceeded max buffer size"));
        return;
      }
      stdoutChunks.push(chunk);
    });

    child.stderr.on("data", (chunk: Buffer) => {
      if (stderrChunks.reduce((acc, b) => acc + b.length, 0) < maxBytes) {
        stderrChunks.push(chunk);
      }
    });

    child.on("error", (err) => {
      failWith(err);
    });

    child.on("close", (code, signal) => {
      if (settled) {
        return;
      }
      settled = true;
      cleanupTimers();
      const stdout = Buffer.concat(stdoutChunks).toString("utf8");
      const stderr = Buffer.concat(stderrChunks).toString("utf8");

      if (timedOut) {
        reject(new Error(`Collector timed out after ${Math.round(timeoutMs / 1000)}s`));
        return;
      }
      if (code !== 0) {
        reject(new Error(stderr.trim() || `Collector exited with code ${code ?? signal ?? "unknown"}`));
        return;
      }
      resolve({ stdout, stderr });
    });
  });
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

  let username = "";
  try {
    username = os.userInfo().username;
  } catch {
    username = "";
  }
  const homeDir = os.homedir();

  const collectorEnv: NodeJS.ProcessEnv = {
    ...process.env,
    PATH: enrichedPath,
    PYTHONUNBUFFERED: "1",
  };
  if (!collectorEnv.USER && username) {
    collectorEnv.USER = username;
  }
  if (!collectorEnv.LOGNAME && (collectorEnv.USER || username)) {
    collectorEnv.LOGNAME = collectorEnv.USER || username;
  }
  if (!collectorEnv.HOME && homeDir) {
    collectorEnv.HOME = homeDir;
  }

  const { stdout } = await execCollectorWithGracefulKill(pythonBin, args, collectorEnv, (timeoutSec + 12) * 1000);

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
