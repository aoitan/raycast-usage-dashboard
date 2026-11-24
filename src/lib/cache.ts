import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type { ServiceUsageRecord, UsageStatusFile } from "../types";

export const DEFAULT_CACHE_RELATIVE_PATH = path.join(".cache", "ai-usage", "status.json");

const VALID_SERVICES = new Set(["claude", "codex", "gemini"]);
const VALID_STATUSES = new Set(["ok", "stale", "error"]);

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

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return Boolean(val) && typeof val === "object" && !Array.isArray(val);
}

function isValidPercent(val: unknown): val is number {
  return typeof val === "number" && Number.isFinite(val) && val >= 0 && val <= 100;
}

function isOptionalStringOrNull(val: unknown): boolean {
  return val === undefined || val === null || typeof val === "string";
}

function isValidUsageBucket(bucket: unknown, requireGroup: boolean): boolean {
  if (!isPlainObject(bucket)) {
    return false;
  }
  if (typeof bucket.label !== "string" || !bucket.label.trim()) {
    return false;
  }
  if (!isValidPercent(bucket.usedPercent) || !isValidPercent(bucket.remainingPercent)) {
    return false;
  }
  if (
    !isOptionalStringOrNull(bucket.resetAt) ||
    !isOptionalStringOrNull(bucket.resetAtRaw) ||
    !isOptionalStringOrNull(bucket.updatedAt) ||
    !isOptionalStringOrNull(bucket.detail)
  ) {
    return false;
  }
  if (bucket.stale !== undefined && typeof bucket.stale !== "boolean") {
    return false;
  }
  if (requireGroup && (typeof bucket.group !== "string" || !bucket.group.trim())) {
    return false;
  }
  return true;
}

function isValidServiceRecord(item: unknown): item is ServiceUsageRecord {
  if (!isPlainObject(item)) {
    return false;
  }
  if (typeof item.service !== "string" || !VALID_SERVICES.has(item.service)) {
    return false;
  }
  if (typeof item.status !== "string" || !VALID_STATUSES.has(item.status)) {
    return false;
  }
  for (const field of ["displayName", "sourceCli", "lastAttemptAt", "usageUrl"] as const) {
    const v = item[field];
    if (typeof v !== "string" || !v.trim()) {
      return false;
    }
  }
  if (
    !isOptionalStringOrNull(item.plan) ||
    !isOptionalStringOrNull(item.resetAt) ||
    !isOptionalStringOrNull(item.resetAtRaw) ||
    !isOptionalStringOrNull(item.updatedAt)
  ) {
    return false;
  }
  if (item.rawSnippet !== undefined && typeof item.rawSnippet !== "string") {
    return false;
  }
  if (item.sessionUsage !== undefined && item.sessionUsage !== null && !isValidUsageBucket(item.sessionUsage, false)) {
    return false;
  }
  if (item.weeklyUsage !== undefined && item.weeklyUsage !== null && !isValidUsageBucket(item.weeklyUsage, false)) {
    return false;
  }
  if (item.extraQuotas !== undefined) {
    if (!Array.isArray(item.extraQuotas)) {
      return false;
    }
    for (const q of item.extraQuotas) {
      if (!isValidUsageBucket(q, true)) {
        return false;
      }
    }
  }
  if (item.error !== undefined && item.error !== null) {
    if (!isPlainObject(item.error) || typeof item.error.code !== "string" || typeof item.error.message !== "string") {
      return false;
    }
  }
  return true;
}

function validateStatusFile(parsed: unknown): string | null {
  if (!isPlainObject(parsed) || !Array.isArray(parsed.services)) {
    return "status.json のフォーマットが不正です (services 配列がありません)";
  }
  if (typeof parsed.generatedAt !== "string") {
    return "status.json のフォーマットが不正です (generatedAt が不正です)";
  }
  for (let i = 0; i < parsed.services.length; i += 1) {
    if (!isValidServiceRecord(parsed.services[i])) {
      return `status.json のサービス項目 [${i}] の構造または数値が不正です`;
    }
  }
  return null;
}

function parseUsageCacheText(
  rawText: string,
  resolved: string,
  staleAfterMinutes: number,
  nowMs: number,
): CacheReadResult {
  try {
    const parsed = JSON.parse(rawText) as unknown;
    const validationError = validateStatusFile(parsed);
    if (validationError) {
      return {
        exists: true,
        cachePath: resolved,
        statusFile: null,
        parseError: validationError,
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
