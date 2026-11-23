import type { ExtraQuotaBucket, ServiceUsageRecord, UsageBucket } from "../types";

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

export function formatLocalTimestamp(isoString: string | null): string {
  if (!isoString) {
    return "-";
  }
  const ms = Date.parse(isoString);
  if (!Number.isFinite(ms)) {
    return isoString;
  }
  return new Date(ms).toLocaleString("ja-JP", { hour12: false });
}

function renderBucketSection(title: string, bucket: UsageBucket | null): string[] {
  if (!bucket) {
    return [`### ${title}`, "- データなし", ""];
  }
  const bar = renderProgressBar(bucket.remainingPercent, 18);
  const remText = formatPercent(bucket.remainingPercent);
  const usedText = formatPercent(bucket.usedPercent);
  const lines = [`### ${title}`, `\`${bar}\` **${remText} left** (${usedText} used)`];
  if (bucket.resetAt) {
    lines.push(`- リセット: \`${bucket.resetAt}\``);
  }
  if (bucket.detail) {
    lines.push(`- 対象モデル: ${bucket.detail}`);
  }
  lines.push("");
  return lines;
}

export function getStatusBadgeLabel(record: ServiceUsageRecord, isCacheAged: boolean): string {
  if (record.status === "error") {
    return "Error";
  }
  if (record.status === "stale" || isCacheAged) {
    return "Stale";
  }
  return "OK";
}

export function buildServiceDetailMarkdown(record: ServiceUsageRecord, isCacheAged: boolean = false): string {
  const lines: string[] = [];
  const planSuffix = record.plan ? ` (${record.plan})` : "";
  lines.push(`## ${record.displayName}${planSuffix}`);
  lines.push("");

  if (record.status === "stale") {
    lines.push("> ⚠️ **Stale キャッシュ表示中**: 直近の更新に失敗したため前回の取得結果を表示しています。");
    lines.push("");
  } else if (isCacheAged && record.status === "ok") {
    lines.push("> 🕒 **キャッシュが古くなっています**: `Cmd+R` で最新データを再取得できます。");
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
      ...renderBucketSection(`Session / Short Window (${record.sessionUsage?.label ?? "5h"})`, record.sessionUsage),
    );
    lines.push(...renderBucketSection(`Weekly Limit (${record.weeklyUsage?.label ?? "Weekly"})`, record.weeklyUsage));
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
        const resetPart = item.resetAt ? ` · ${item.resetAt}` : "";
        lines.push(`  - ${item.label}: \`${bar}\` **${formatPercent(item.remainingPercent)} left**${resetPart}`);
      }
    }
    lines.push("");
  }

  return lines.join("\n");
}

export function buildClipboardSummary(record: ServiceUsageRecord): string {
  const parts: string[] = [
    `${record.displayName}${record.plan ? ` (${record.plan})` : ""} [${record.status.toUpperCase()}]`,
  ];
  if (record.sessionUsage) {
    const reset = record.sessionUsage.resetAt ? ` (reset: ${record.sessionUsage.resetAt})` : "";
    parts.push(`Session: ${formatPercent(record.sessionUsage.remainingPercent)} left${reset}`);
  }
  if (record.weeklyUsage) {
    const reset = record.weeklyUsage.resetAt ? ` (reset: ${record.weeklyUsage.resetAt})` : "";
    parts.push(`Weekly: ${formatPercent(record.weeklyUsage.remainingPercent)} left${reset}`);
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

export function buildMenuBarTitle(services: ServiceUsageRecord[]): string {
  const values: number[] = [];
  for (const svc of services) {
    if (svc.status === "error") {
      continue;
    }
    if (svc.sessionUsage) {
      values.push(svc.sessionUsage.remainingPercent);
    }
    if (svc.weeklyUsage) {
      values.push(svc.weeklyUsage.remainingPercent);
    }
  }
  if (values.length === 0) {
    return "AI --";
  }
  const minVal = Math.min(...values);
  return `AI ${formatPercent(minVal)}`;
}
