import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type { UsageStatusFile } from "../types";

export const DEFAULT_CACHE_RELATIVE_PATH = path.join(".cache", "ai-usage", "status.json");

export interface CacheReadResult {
  exists: boolean;
  cachePath: string;
  statusFile: UsageStatusFile | null;
  parseError: string | null;
  isCacheStale: boolean;
  ageMinutes: number | null;
}

export function expandHome(inputPath: string): string {
  const trimmed = inputPath.trim();
  if (!trimmed) {
    return trimmed;
  }
  if (trimmed === "~") {
    return os.homedir();
  }
  if (trimmed.startsWith("~/") || trimmed.startsWith("~\\")) {
    return path.join(os.homedir(), trimmed.slice(2));
  }
  return trimmed;
}

export function resolveCachePath(configuredPath?: string): string {
  const trimmed = configuredPath?.trim() ?? "";
  if (!trimmed) {
    return path.join(os.homedir(), DEFAULT_CACHE_RELATIVE_PATH);
  }
  return path.resolve(expandHome(trimmed));
}

export function parsePositiveInt(raw: string | undefined, fallback: number): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw.trim(), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

export function isRecordAged(updatedAt: string | null, staleAfterMinutes: number, nowMs: number = Date.now()): boolean {
  if (!updatedAt) {
    return true;
  }
  const parsedMs = Date.parse(updatedAt);
  if (!Number.isFinite(parsedMs)) {
    return true;
  }
  const ageMinutes = (nowMs - parsedMs) / 60000;
  return ageMinutes >= staleAfterMinutes;
}

function parseUsageCacheText(
  rawText: string,
  resolved: string,
  staleAfterMinutes: number,
  nowMs: number,
): CacheReadResult {
  try {
    const parsed = JSON.parse(rawText) as unknown;
    if (!parsed || typeof parsed !== "object" || !Array.isArray((parsed as UsageStatusFile).services)) {
      return {
        exists: true,
        cachePath: resolved,
        statusFile: null,
        parseError: "status.json のフォーマットが不正です (services 配列がありません)",
        isCacheStale: true,
        ageMinutes: null,
      };
    }

    const statusFile = parsed as UsageStatusFile;
    const generatedMs = Date.parse(statusFile.generatedAt);
    const ageMinutes = Number.isFinite(generatedMs) ? Math.max(0, Math.round((nowMs - generatedMs) / 60000)) : null;
    const isCacheStale = ageMinutes === null ? true : ageMinutes >= staleAfterMinutes;

    return {
      exists: true,
      cachePath: resolved,
      statusFile,
      parseError: null,
      isCacheStale,
      ageMinutes,
    };
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return {
      exists: true,
      cachePath: resolved,
      statusFile: null,
      parseError: `status.json の JSON パースに失敗しました: ${message}`,
      isCacheStale: true,
      ageMinutes: null,
    };
  }
}

export function readUsageCache(
  cachePath: string,
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): CacheReadResult {
  const resolved = expandHome(cachePath);
  if (!fs.existsSync(resolved)) {
    return {
      exists: false,
      cachePath: resolved,
      statusFile: null,
      parseError: null,
      isCacheStale: true,
      ageMinutes: null,
    };
  }

  let rawText = "";
  try {
    rawText = fs.readFileSync(resolved, "utf8");
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return {
      exists: true,
      cachePath: resolved,
      statusFile: null,
      parseError: `キャッシュファイルの読み込みに失敗しました: ${message}`,
      isCacheStale: true,
      ageMinutes: null,
    };
  }

  return parseUsageCacheText(rawText, resolved, staleAfterMinutes, nowMs);
}

export async function readUsageCacheAsync(
  cachePath: string,
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): Promise<CacheReadResult> {
  const resolved = expandHome(cachePath);
  try {
    const rawText = await fs.promises.readFile(resolved, "utf8");
    return parseUsageCacheText(rawText, resolved, staleAfterMinutes, nowMs);
  } catch (err) {
    const code = err && typeof err === "object" && "code" in err ? String((err as { code?: unknown }).code) : "";
    if (code === "ENOENT") {
      return {
        exists: false,
        cachePath: resolved,
        statusFile: null,
        parseError: null,
        isCacheStale: true,
        ageMinutes: null,
      };
    }
    const message = err instanceof Error ? err.message : String(err);
    return {
      exists: true,
      cachePath: resolved,
      statusFile: null,
      parseError: `キャッシュファイルの読み込みに失敗しました: ${message}`,
      isCacheStale: true,
      ageMinutes: null,
    };
  }
}
