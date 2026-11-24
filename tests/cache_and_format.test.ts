import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { expandHome, readUsageCache, readUsageCacheAsync, resolveCachePath } from "../src/lib/cache.ts";
import {
  buildClipboardSummary,
  buildMenuBarTitle,
  buildServiceDetailMarkdown,
  formatRelativeTimeJa,
  formatResetCompact,
  formatResetDisplay,
  getEffectiveServiceStatus,
  getRemainingTone,
  isRecordAged,
  renderProgressBar,
} from "../src/lib/format.ts";
import type { ServiceUsageRecord, UsageStatusFile } from "../src/types.ts";

function makeSampleRecord(overrides: Partial<ServiceUsageRecord> = {}): ServiceUsageRecord {
  return {
    service: "codex",
    displayName: "ChatGPT (Codex)",
    sourceCli: "codex",
    plan: "Plus",
    status: "ok",
    sessionUsage: {
      label: "5h limit",
      usedPercent: 65,
      remainingPercent: 35,
      resetAt: "02:00",
    },
    weeklyUsage: {
      label: "Weekly limit",
      usedPercent: 48,
      remainingPercent: 52,
      resetAt: "17:55 on 26 Nov",
    },
    extraQuotas: [],
    resetAt: "02:00",
    updatedAt: "2026-11-23T15:00:00Z",
    lastAttemptAt: "2026-11-23T15:00:00Z",
    error: null,
    usageUrl: "https://chatgpt.com/codex/settings/usage",
    rawSnippet: "5h limit: 35% left",
    ...overrides,
  };
}

test("expandHome and resolveCachePath expand tilde and fall back to default", () => {
  const home = os.homedir();
  assert.equal(expandHome("~/foo/bar.json"), path.join(home, "foo/bar.json"));
  assert.equal(resolveCachePath(""), path.join(home, ".cache", "ai-usage", "status.json"));
  assert.equal(resolveCachePath("~/.cache/ai-usage/custom.json"), path.join(home, ".cache/ai-usage/custom.json"));
});

test("readUsageCache handles missing, valid, and corrupted files safely", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ai-usage-cache-test-"));
  try {
    const missingPath = path.join(tmpDir, "missing.json");
    const missingRes = readUsageCache(missingPath, 60, Date.parse("2026-11-23T15:30:00Z"));
    assert.equal(missingRes.exists, false);
    assert.equal(missingRes.statusFile, null);
    assert.equal(missingRes.parseError, null);

    const validPath = path.join(tmpDir, "status.json");
    const payload: UsageStatusFile = {
      schemaVersion: 1,
      generatedAt: "2026-11-23T15:00:00Z",
      collectorDurationMs: 1200,
      services: [makeSampleRecord()],
    };
    fs.writeFileSync(validPath, JSON.stringify(payload), "utf8");
    const validRes = readUsageCache(validPath, 60, Date.parse("2026-11-23T15:30:00Z"));
    assert.equal(validRes.exists, true);
    assert.equal(validRes.parseError, null);
    assert.equal(validRes.isCacheStale, false);
    assert.equal(validRes.ageMinutes, 30);
    assert.equal(validRes.statusFile?.services.length, 1);

    const staleRes = readUsageCache(validPath, 15, Date.parse("2026-11-23T15:30:00Z"));
    assert.equal(staleRes.isCacheStale, true);

    const corruptPath = path.join(tmpDir, "corrupt.json");
    fs.writeFileSync(corruptPath, "{not valid json", "utf8");
    const corruptRes = readUsageCache(corruptPath, 60);
    assert.equal(corruptRes.exists, true);
    assert.equal(corruptRes.statusFile, null);
    assert.ok(corruptRes.parseError);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("readUsageCacheAsync handles missing, valid, and corrupted files safely", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ai-usage-cache-async-test-"));
  try {
    const missingRes = await readUsageCacheAsync(
      path.join(tmpDir, "missing.json"),
      60,
      Date.parse("2026-11-23T15:30:00Z"),
    );
    assert.equal(missingRes.exists, false);
    assert.equal(missingRes.statusFile, null);
    assert.equal(missingRes.parseError, null);

    const validPath = path.join(tmpDir, "status.json");
    const payload: UsageStatusFile = {
      schemaVersion: 1,
      generatedAt: "2026-11-23T15:00:00Z",
      collectorDurationMs: 1200,
      services: [makeSampleRecord()],
    };
    fs.writeFileSync(validPath, JSON.stringify(payload), "utf8");
    const validRes = await readUsageCacheAsync(validPath, 60, Date.parse("2026-11-23T15:30:00Z"));
    assert.equal(validRes.exists, true);
    assert.equal(validRes.parseError, null);
    assert.equal(validRes.isCacheStale, false);
    assert.equal(validRes.statusFile?.services.length, 1);

    const corruptPath = path.join(tmpDir, "corrupt.json");
    fs.writeFileSync(corruptPath, "{bad json", "utf8");
    const corruptRes = await readUsageCacheAsync(corruptPath, 60);
    assert.equal(corruptRes.exists, true);
    assert.equal(corruptRes.statusFile, null);
    assert.ok(corruptRes.parseError);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("isRecordAged checks timestamp threshold", () => {
  const now = Date.parse("2026-11-23T16:00:00Z");
  assert.equal(isRecordAged("2026-11-23T15:30:00Z", 60, now), false);
  assert.equal(isRecordAged("2026-11-23T14:30:00Z", 60, now), true);
  assert.equal(isRecordAged(null, 60, now), true);
});

test("renderProgressBar and getRemainingTone work across boundary values", () => {
  assert.equal(renderProgressBar(0, 10), "[░░░░░░░░░░]");
  assert.equal(renderProgressBar(35, 10), "[████░░░░░░]");
  assert.equal(renderProgressBar(100, 10), "[██████████]");
  assert.equal(renderProgressBar(140, 10), "[██████████]");
  assert.equal(renderProgressBar(-5, 10), "[░░░░░░░░░░]");

  assert.equal(getRemainingTone(75), "green");
  assert.equal(getRemainingTone(50), "green");
  assert.equal(getRemainingTone(49.9), "orange");
  assert.equal(getRemainingTone(20), "orange");
  assert.equal(getRemainingTone(19.9), "red");
});

test("formatRelativeTimeJa formats minutes and hours", () => {
  const now = Date.parse("2026-11-23T16:00:00Z");
  assert.equal(formatRelativeTimeJa(null, now), "未取得");
  assert.equal(formatRelativeTimeJa("2026-11-23T15:59:30Z", now), "たった今");
  assert.equal(formatRelativeTimeJa("2026-11-23T15:45:00Z", now), "15分前");
  assert.equal(formatRelativeTimeJa("2026-11-23T13:00:00Z", now), "3時間前");
});

test("buildServiceDetailMarkdown formats ok, stale, extraQuotas, and error states", () => {
  const okWithExtra = makeSampleRecord({
    service: "gemini",
    displayName: "Gemini (Antigravity)",
    sourceCli: "agy",
    plan: "Antigravity",
    extraQuotas: [
      {
        group: "CLAUDE AND GPT MODELS",
        label: "Weekly Limit Remaining",
        usedPercent: 0,
        remainingPercent: 100,
        resetAt: null,
        detail: "Claude Opus 5.5",
      },
    ],
  });
  const fixedNow = Date.parse("2026-11-23T15:10:00Z");
  const mdOk = buildServiceDetailMarkdown(okWithExtra, 60, fixedNow);
  assert.match(mdOk, /Gemini \(Antigravity\)/);
  assert.match(mdOk, /35% left/);
  assert.match(mdOk, /CLAUDE AND GPT MODELS/);

  const errRecord = makeSampleRecord({
    service: "claude",
    displayName: "Claude Code",
    status: "error",
    sessionUsage: null,
    weeklyUsage: null,
    resetAt: null,
    updatedAt: null,
    error: { code: "AUTH_REQUIRED", message: "claude auth login が必要です" },
  });
  const mdErr = buildServiceDetailMarkdown(errRecord, 60, fixedNow);
  assert.match(mdErr, /AUTH_REQUIRED/);
  assert.match(mdErr, /claude auth login が必要です/);

  const summary = buildClipboardSummary(okWithExtra, 60, fixedNow);
  assert.match(summary, /Gemini \(Antigravity\)/);
  assert.match(summary, /35%/);
});

test("buildMenuBarTitle summarizes lowest remaining quota", () => {
  const services = [
    makeSampleRecord({
      service: "codex",
      sessionUsage: { label: "5h", usedPercent: 65, remainingPercent: 35, resetAt: "02:00" },
    }),
    makeSampleRecord({
      service: "gemini",
      sessionUsage: { label: "5h", usedPercent: 5, remainingPercent: 95, resetAt: "4h" },
    }),
  ];
  assert.equal(buildMenuBarTitle(services, 60, Date.parse("2026-11-23T15:10:00Z")), "AI 35%");
  assert.equal(buildMenuBarTitle([], 60, Date.parse("2026-11-23T15:10:00Z")), "AI --");
});

test("readUsageCache rejects malformed service entries without crashing UI", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ai-usage-malformed-test-"));
  try {
    const cases: unknown[] = [
      { schemaVersion: 1, generatedAt: "2026-11-23T15:00:00Z", services: [null] },
      { schemaVersion: 1, generatedAt: "2026-11-23T15:00:00Z", services: [{ service: "codex" }] },
      {
        schemaVersion: 1,
        generatedAt: "2026-11-23T15:00:00Z",
        services: [
          makeSampleRecord({ sessionUsage: { label: "5h", usedPercent: 120, remainingPercent: 0, resetAt: null } }),
        ],
      },
    ];
    for (let i = 0; i < cases.length; i++) {
      const p = path.join(tmpDir, `bad_${i}.json`);
      fs.writeFileSync(p, JSON.stringify(cases[i]), "utf8");
      const syncRes = readUsageCache(p, 60);
      assert.equal(syncRes.statusFile, null);
      assert.ok(syncRes.parseError);
      const asyncRes = await readUsageCacheAsync(p, 60);
      assert.equal(asyncRes.statusFile, null);
      assert.ok(asyncRes.parseError);
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("aged ok records consistently render as stale across status, menu bar, summary, and detail", () => {
  const fourDaysLater = Date.parse("2026-11-27T15:00:00Z");
  const agedOk = makeSampleRecord({
    status: "ok",
    updatedAt: "2026-11-23T15:00:00Z",
  });
  assert.equal(getEffectiveServiceStatus(agedOk, 60, fourDaysLater), "stale");
  assert.equal(buildMenuBarTitle([agedOk], 60, fourDaysLater), "AI 35% ⚠");
  assert.match(buildClipboardSummary(agedOk, 60, fourDaysLater), /\[STALE\]/);
  assert.match(buildServiceDetailMarkdown(agedOk, 60, fourDaysLater), /キャッシュが古くなっています|Stale/);
});

test("dynamic reset formatting updates countdown over time and marks unknown formats", () => {
  const resetIso = "2026-11-24T05:00:00+09:00";
  const t1 = Date.parse("2026-11-24T02:00:00+09:00");
  const t2 = Date.parse("2026-11-24T04:15:00+09:00");
  const t3 = Date.parse("2026-11-24T05:05:00+09:00");

  assert.match(formatResetCompact(resetIso, "in 3h", t1), /3h/);
  assert.match(formatResetCompact(resetIso, "in 3h", t2), /45m/);
  assert.equal(formatResetCompact(resetIso, "in 3h", t3), "リセット済");
  assert.equal(formatResetDisplay(resetIso, "in 3h", t3), "リセット済み");

  assert.equal(formatResetCompact(null, "soonish", t1), "不明");
  assert.match(formatResetDisplay(null, "soonish", t1), /^不明 \(soonish\)$/);
  assert.equal(formatResetCompact("8:49am (Asia/Tokyo)", undefined, t1), "不明");
  assert.equal(formatResetDisplay("8:49am (Asia/Tokyo)", undefined, t1), "不明 (8:49am (Asia/Tokyo))");
  assert.equal(formatResetCompact("Quota available", undefined, t1), "");
  assert.equal(formatResetDisplay("Quota available", undefined, t1), "枠あり (リセット不要)");
});
