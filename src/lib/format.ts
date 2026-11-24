import type { ExtraQuotaBucket, ServiceStatus, ServiceUsageRecord, UsageBucket } from "../types";

export type RemainingTone = "green" | "orange" | "red";

export function clampPercent(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.max(0, Math.min(100, value));
}

export function formatPercent(value: number): string {
  const clamped = clampPercent(value);
  return Number.isInteger(clamped) ? `${clamped}%` : `${Number(clamped.toFixed(2))}%`;
}

export function renderProgressBar(remainingPercent: number, width: number = 12): string {
  const safeWidth = Math.max(4, width);
  const clamped = clampPercent(remainingPercent);
  const filled = Math.round((clamped / 100) * safeWidth);
  const empty = Math.max(0, safeWidth - filled);
  return `[${"█".repeat(filled)}${"░".repeat(empty)}]`;
}

export function getRemainingTone(remainingPercent: number): RemainingTone {
  const clamped = clampPercent(remainingPercent);
  if (clamped >= 50) {
    return "green";
  }
  if (clamped >= 20) {
    return "orange";
  }
  return "red";
}

export function isRecordAged(
  updatedAt: string | null | undefined,
  staleAfterMinutes: number,
  nowMs: number = Date.now(),
): boolean {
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

export function getEffectiveServiceStatus(
  record: ServiceUsageRecord,
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): ServiceStatus {
  if (record.status === "error") {
    return "error";
  }
  if (record.status === "stale") {
    return "stale";
  }
  if (record.sessionUsage?.stale === true || record.weeklyUsage?.stale === true) {
    return "stale";
  }
  if (isRecordAged(record.updatedAt, staleAfterMinutes, nowMs)) {
    return "stale";
  }
  return "ok";
}

export function formatRelativeTimeJa(isoString: string | null, nowMs: number = Date.now()): string {
  if (!isoString) {
    return "未取得";
  }
  const targetMs = Date.parse(isoString);
  if (!Number.isFinite(targetMs)) {
    return isoString;
  }
  const diffSec = Math.max(0, Math.floor((nowMs - targetMs) / 1000));
  if (diffSec < 60) {
    return "たった今";
  }
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) {
    return `${diffMin}分前`;
  }
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 24) {
    return `${diffHours}時間前`;
  }
  const diffDays = Math.floor(diffHours / 24);
  return `${diffDays}日前`;
}

export function formatLocalTimestamp(isoString: string | null | undefined): string {
  if (!isoString) {
    return "-";
  }
  const ms = Date.parse(isoString);
  if (!Number.isFinite(ms)) {
    return isoString;
  }
  return new Date(ms).toLocaleString("ja-JP", { hour12: false });
}

function formatCountdownDuration(diffMs: number): string {
  const totalMinutes = Math.floor(Math.max(0, diffMs) / 60000);
  if (totalMinutes < 1) {
    return "1m未満";
  }
  const days = Math.floor(totalMinutes / (60 * 24));
  const hours = Math.floor((totalMinutes % (60 * 24)) / 60);
  const mins = totalMinutes % 60;
  if (days > 0) {
    return hours > 0 ? `${days}d ${hours}h` : `${days}d`;
  }
  if (hours > 0) {
    return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`;
  }
  return `${mins}m`;
}

function formatAbsoluteHint(targetMs: number, nowMs: number): string {
  const target = new Date(targetMs);
  const now = new Date(nowMs);
  const sameDay =
    target.getFullYear() === now.getFullYear() &&
    target.getMonth() === now.getMonth() &&
    target.getDate() === now.getDate();
  const hh = String(target.getHours()).padStart(2, "0");
  const mm = String(target.getMinutes()).padStart(2, "0");
  if (sameDay) {
    return `${hh}:${mm}`;
  }
  return `${target.getMonth() + 1}/${target.getDate()} ${hh}:${mm}`;
}

function parseResetTimestampMs(resetAtIso: string | null | undefined): number | null {
  if (!resetAtIso) {
    return null;
  }
  const targetMs = Date.parse(resetAtIso);
  return Number.isFinite(targetMs) ? targetMs : null;
}

function resolveFallbackResetText(resetAtIso: string | null | undefined, resetAtRaw?: string | null): string {
  // 旧フォーマットキャッシュ (resetAt に生文字列のみ保存) への後方互換フォールバック
  return resetAtRaw?.trim() || resetAtIso?.trim() || "";
}

export function formatResetDisplay(
  resetAtIso: string | null | undefined,
  resetAtRaw?: string | null,
  nowMs: number = Date.now(),
): string {
  const targetMs = parseResetTimestampMs(resetAtIso);
  if (targetMs !== null) {
    const diffMs = targetMs - nowMs;
    if (diffMs <= 0) {
      return "リセット済み";
    }
    return `あと ${formatCountdownDuration(diffMs)} (${formatAbsoluteHint(targetMs, nowMs)})`;
  }
  const rawTrimmed = resolveFallbackResetText(resetAtIso, resetAtRaw);
  if (rawTrimmed) {
    if (rawTrimmed.toLowerCase() === "quota available") {
      return "枠あり (リセット不要)";
    }
    return `不明 (${rawTrimmed})`;
  }
  return "-";
}

export function formatResetCompact(
  resetAtIso: string | null | undefined,
  resetAtRaw?: string | null,
  nowMs: number = Date.now(),
): string {
  const targetMs = parseResetTimestampMs(resetAtIso);
  if (targetMs !== null) {
    const diffMs = targetMs - nowMs;
    if (diffMs <= 0) {
      return "リセット済";
    }
    return `あと ${formatCountdownDuration(diffMs)}`;
  }
  const rawTrimmed = resolveFallbackResetText(resetAtIso, resetAtRaw);
  if (rawTrimmed) {
    if (rawTrimmed.toLowerCase() === "quota available") {
      return "";
    }
    return "不明";
  }
  return "";
}

function renderBucketSection(title: string, bucket: UsageBucket | null, nowMs: number): string[] {
  if (!bucket) {
    return [`### ${title}`, "- データなし", ""];
  }
  const staleSuffix = bucket.stale ? " ⚠️ [前回値 / Stale]" : "";
  const bar = renderProgressBar(bucket.remainingPercent, 18);
  const remText = formatPercent(bucket.remainingPercent);
  const usedText = formatPercent(bucket.usedPercent);
  const lines = [`### ${title}${staleSuffix}`, `\`${bar}\` **${remText} left** (${usedText} used)`];
  const resetText = formatResetDisplay(bucket.resetAt, bucket.resetAtRaw, nowMs);
  if (resetText !== "-") {
    lines.push(`- リセット: \`${resetText}\``);
  }
  if (bucket.stale && bucket.updatedAt) {
    lines.push(
      `- 前回取得: ${formatRelativeTimeJa(bucket.updatedAt, nowMs)} (${formatLocalTimestamp(bucket.updatedAt)})`,
    );
  }
  if (bucket.detail) {
    lines.push(`- 対象モデル: ${bucket.detail}`);
  }
  lines.push("");
  return lines;
}

export function getStatusBadgeLabel(
  record: ServiceUsageRecord,
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): string {
  const effective = getEffectiveServiceStatus(record, staleAfterMinutes, nowMs);
  if (effective === "error") {
    return "Error";
  }
  if (effective === "stale") {
    return "Stale";
  }
  return "OK";
}

export function buildServiceDetailMarkdown(
  record: ServiceUsageRecord,
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): string {
  const lines: string[] = [];
  const planSuffix = record.plan ? ` (${record.plan})` : "";
  const effectiveStatus = getEffectiveServiceStatus(record, staleAfterMinutes, nowMs);

  lines.push(`## ${record.displayName}${planSuffix}`);
  lines.push("");

  if (record.status === "stale") {
    lines.push("> ⚠️ **Stale キャッシュ表示中**: 直近の更新に失敗したため前回の取得結果を表示しています。");
    lines.push("");
  } else if (effectiveStatus === "stale" && record.status === "ok") {
    lines.push("> 🕒 **キャッシュが古くなっています (Stale)**: `Cmd+R` で最新データを再取得できます。");
    lines.push("");
  }

  if (record.error) {
    lines.push(`### エラー詳細 (\`${record.error.code}\`)`);
    lines.push(record.error.message);
    lines.push("");
    if (record.error.code === "AUTH_REQUIRED") {
      lines.push(`- Web確認: [${record.usageUrl}](${record.usageUrl})`);
      lines.push("- ログイン後は `Enter` または `Cmd+R`（Refresh All Services）で再取得してください。");
      lines.push(`- 手動で一時登録する場合は \`collect_usage.py --set-manual ${record.service}\` も利用できます。`);
      lines.push("");
    }
  }

  if (record.sessionUsage || record.weeklyUsage) {
    lines.push(
      ...renderBucketSection(
        `Session / Short Window (${record.sessionUsage?.label ?? "5h"})`,
        record.sessionUsage,
        nowMs,
      ),
    );
    lines.push(
      ...renderBucketSection(`Weekly Limit (${record.weeklyUsage?.label ?? "Weekly"})`, record.weeklyUsage, nowMs),
    );
  } else if (!record.error) {
    lines.push("利用枠データがありません。`Refresh All Services` を実行してください。");
    lines.push("");
  }

  if (record.extraQuotas && record.extraQuotas.length > 0) {
    lines.push("### その他のモデル枠 (Extra Quotas)");
    const grouped = new Map<string, ExtraQuotaBucket[]>();
    for (const q of record.extraQuotas) {
      const list = grouped.get(q.group) ?? [];
      list.push(q);
      grouped.set(q.group, list);
    }
    for (const [group, items] of grouped.entries()) {
      lines.push(`- **${group}**`);
      for (const item of items) {
        const bar = renderProgressBar(item.remainingPercent, 10);
        const compactReset = formatResetCompact(item.resetAt, item.resetAtRaw, nowMs);
        const resetPart = compactReset ? ` · ${compactReset}` : "";
        const staleTag = item.stale ? " [Stale]" : "";
        lines.push(
          `  - ${item.label}: \`${bar}\` **${formatPercent(item.remainingPercent)} left**${resetPart}${staleTag}`,
        );
      }
    }
    lines.push("");
  }

  return lines.join("\n");
}

export function buildClipboardSummary(
  record: ServiceUsageRecord,
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): string {
  const effectiveStatus = getEffectiveServiceStatus(record, staleAfterMinutes, nowMs);
  const parts: string[] = [
    `${record.displayName}${record.plan ? ` (${record.plan})` : ""} [${effectiveStatus.toUpperCase()}]`,
  ];
  if (record.sessionUsage) {
    const resetStr = formatResetCompact(record.sessionUsage.resetAt, record.sessionUsage.resetAtRaw, nowMs);
    const reset = resetStr ? ` (reset: ${resetStr})` : "";
    const staleTag = record.sessionUsage.stale ? " [Stale]" : "";
    parts.push(`Session: ${formatPercent(record.sessionUsage.remainingPercent)} left${reset}${staleTag}`);
  }
  if (record.weeklyUsage) {
    const resetStr = formatResetCompact(record.weeklyUsage.resetAt, record.weeklyUsage.resetAtRaw, nowMs);
    const reset = resetStr ? ` (reset: ${resetStr})` : "";
    const staleTag = record.weeklyUsage.stale ? " [Stale]" : "";
    parts.push(`Weekly: ${formatPercent(record.weeklyUsage.remainingPercent)} left${reset}${staleTag}`);
  }
  if (record.error) {
    parts.push(`Error: ${record.error.code} - ${record.error.message}`);
  }
  return parts.join(" | ");
}

export function getPrimaryRemainingPercent(record: ServiceUsageRecord): number | null {
  if (record.sessionUsage) {
    return record.sessionUsage.remainingPercent;
  }
  if (record.weeklyUsage) {
    return record.weeklyUsage.remainingPercent;
  }
  return null;
}

export function buildMenuBarTitle(
  services: ServiceUsageRecord[],
  staleAfterMinutes: number = 60,
  nowMs: number = Date.now(),
): string {
  const values: number[] = [];
  let hasStale = false;
  let hasError = false;

  for (const svc of services) {
    const effective = getEffectiveServiceStatus(svc, staleAfterMinutes, nowMs);
    if (effective === "error") {
      hasError = true;
      continue;
    }
    if (effective === "stale") {
      hasStale = true;
    }
    if (svc.sessionUsage) {
      values.push(svc.sessionUsage.remainingPercent);
    }
    if (svc.weeklyUsage) {
      values.push(svc.weeklyUsage.remainingPercent);
    }
  }
  if (values.length === 0) {
    return hasError ? "AI !" : "AI --";
  }
  const minVal = Math.min(...values);
  return hasStale ? `AI ${formatPercent(minVal)} ⚠` : `AI ${formatPercent(minVal)}`;
}
