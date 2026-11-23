import { Action, ActionPanel, Color, Icon, Keyboard, List, Toast, getPreferenceValues, showToast } from "@raycast/api";
import { useCallback, useEffect, useState } from "react";

import { RawLogDetail } from "./components/RawLogDetail";
import { ServiceDetail } from "./components/ServiceDetail";
import {
  type CacheReadResult,
  isRecordAged,
  parsePositiveInt,
  readUsageCacheAsync,
  resolveCachePath,
} from "./lib/cache";
import { runCollector } from "./lib/collector";
import {
  buildClipboardSummary,
  formatPercent,
  formatRelativeTimeJa,
  getPrimaryRemainingPercent,
  getRemainingTone,
} from "./lib/format";
import type { ExtensionPreferences, ServiceId, ServiceUsageRecord } from "./types";

function toneToRaycastColor(tone: "green" | "orange" | "red"): Color {
  switch (tone) {
    case "green":
      return Color.Green;
    case "orange":
      return Color.Orange;
    case "red":
      return Color.Red;
  }
}

function getServiceIcon(record: ServiceUsageRecord, isAged: boolean): List.Item.Props["icon"] {
  if (record.status === "error") {
    return { source: Icon.XMarkCircle, tintColor: Color.Red };
  }
  if (record.status === "stale" || isAged) {
    return { source: Icon.Clock, tintColor: Color.Yellow };
  }
  const primaryRemaining = getPrimaryRemainingPercent(record);
  const tintColor = primaryRemaining !== null ? toneToRaycastColor(getRemainingTone(primaryRemaining)) : Color.Green;
  return { source: Icon.CheckCircle, tintColor };
}

function getBucketTagColor(remainingPercent: number, status: ServiceUsageRecord["status"]): Color {
  if (status === "stale") {
    return Color.Yellow;
  }
  return toneToRaycastColor(getRemainingTone(remainingPercent));
}

function buildItemAccessories(record: ServiceUsageRecord, isAged: boolean): List.Item.Accessory[] {
  const accessories: List.Item.Accessory[] = [];

  if (record.status === "stale" || (record.status === "ok" && isAged)) {
    accessories.push({
      tag: { value: "STALE", color: Color.Yellow },
      tooltip: "キャッシュが古い、または最新取得に失敗したため前回値を表示しています",
    });
  }

  if (record.status === "error" && !record.sessionUsage && !record.weeklyUsage) {
    accessories.push({
      tag: { value: record.error?.code ?? "ERROR", color: Color.Red },
      tooltip: record.error?.message ?? "取得エラー",
    });
    return accessories;
  }

  if (record.sessionUsage) {
    accessories.push({
      tag: {
        value: `5h ${formatPercent(record.sessionUsage.remainingPercent)}`,
        color: getBucketTagColor(record.sessionUsage.remainingPercent, record.status),
      },
      tooltip: `${record.sessionUsage.label}: ${formatPercent(record.sessionUsage.remainingPercent)} left`,
    });
  }

  if (record.weeklyUsage) {
    accessories.push({
      tag: {
        value: `Wk ${formatPercent(record.weeklyUsage.remainingPercent)}`,
        color: getBucketTagColor(record.weeklyUsage.remainingPercent, record.status),
      },
      tooltip: `${record.weeklyUsage.label}: ${formatPercent(record.weeklyUsage.remainingPercent)} left`,
    });
  }

  if (record.resetAt) {
    accessories.push({
      text: record.resetAt,
      tooltip: `Reset: ${record.resetAt}`,
    });
  }

  return accessories;
}

export default function Command() {
  const prefs = getPreferenceValues<ExtensionPreferences>();
  const cachePath = resolveCachePath(prefs.cacheFilePath);
  const staleAfterMinutes = parsePositiveInt(prefs.staleAfterMinutes, 60);
  const timeoutSeconds = parsePositiveInt(prefs.timeoutSeconds, 15);

  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [cacheState, setCacheState] = useState<CacheReadResult>({
    exists: true,
    cachePath,
    statusFile: null,
    parseError: null,
    isCacheStale: false,
    ageMinutes: null,
  });

  const reloadFromCache = useCallback(async () => {
    const next = await readUsageCacheAsync(cachePath, staleAfterMinutes);
    setCacheState(next);
    return next;
  }, [cachePath, staleAfterMinutes]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const next = await readUsageCacheAsync(cachePath, staleAfterMinutes);
        if (!cancelled) {
          setCacheState(next);
        }
      } finally {
        if (!cancelled) {
          setIsInitialLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [cachePath, staleAfterMinutes]);

  const handleRefresh = useCallback(
    async (service?: ServiceId): Promise<CacheReadResult> => {
      setIsRefreshing(true);
      const label = service ? `${service} の利用枠を更新中...` : "全サービスの利用枠を取得中...";
      const toast = await showToast({ style: Toast.Style.Animated, title: label });
      try {
        await runCollector({
          cachePath,
          service,
          timeoutSeconds,
          collectorScriptPath: prefs.collectorScriptPath,
          codexWorkdir: prefs.codexWorkdir,
        });
        const next = await reloadFromCache();
        toast.style = Toast.Style.Success;
        toast.title = service ? `${service} を更新しました` : "利用枠を更新しました";
        return next;
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        const next = await reloadFromCache();
        toast.style = Toast.Style.Failure;
        toast.title = "利用枠の更新に失敗しました";
        toast.message = message;
        return next;
      } finally {
        setIsRefreshing(false);
      }
    },
    [cachePath, prefs.codexWorkdir, prefs.collectorScriptPath, reloadFromCache, timeoutSeconds],
  );

  const services = cacheState.statusFile?.services ?? [];
  const navigationSubtitle = cacheState.statusFile
    ? `最終更新: ${formatRelativeTimeJa(cacheState.statusFile.generatedAt)}`
    : undefined;

  return (
    <List
      isLoading={isInitialLoading || isRefreshing}
      searchBarPlaceholder="サービス名やプランで絞り込み (Claude, Codex, Gemini)..."
      navigationTitle={navigationSubtitle ? `AI Usage Dashboard — ${navigationSubtitle}` : "AI Usage Dashboard"}
    >
      {cacheState.parseError && (
        <List.EmptyView
          icon={{ source: Icon.ExclamationMark, tintColor: Color.Red }}
          title="キャッシュの読み込みに失敗しました"
          description={cacheState.parseError}
          actions={
            <ActionPanel>
              <Action title="Refresh All Services" icon={Icon.ArrowClockwise} onAction={() => handleRefresh()} />
              <Action.ShowInFinder title="Reveal Cache File in Finder" path={cachePath} />
            </ActionPanel>
          }
        />
      )}

      {!isInitialLoading && !cacheState.parseError && (!cacheState.exists || services.length === 0) && (
        <List.EmptyView
          icon={Icon.Gauge}
          title="利用枠キャッシュがまだありません"
          description={`Enter または Cmd+R で Collector を実行し、${cachePath} を生成してください。`}
          actions={
            <ActionPanel>
              <Action title="Collect Usage Now" icon={Icon.ArrowClockwise} onAction={() => handleRefresh()} />
              <Action.OpenInBrowser title="Open Claude Usage" url="https://claude.ai/settings/usage" />
              <Action.OpenInBrowser title="Open Codex Usage" url="https://chatgpt.com/codex/settings/usage" />
            </ActionPanel>
          }
        />
      )}

      {services.map((record) => {
        const recordAged = isRecordAged(record.updatedAt, staleAfterMinutes);
        const subtitle =
          record.status === "error" && record.error ? record.error.code : (record.plan ?? record.sourceCli);

        return (
          <List.Item
            key={record.service}
            id={record.service}
            icon={getServiceIcon(record, recordAged)}
            title={record.displayName}
            subtitle={subtitle}
            keywords={[record.service, record.displayName, record.sourceCli, record.plan ?? ""]}
            accessories={buildItemAccessories(record, recordAged)}
            actions={
              <ActionPanel>
                <Action.Push
                  title="View Details"
                  icon={Icon.Sidebar}
                  target={
                    <ServiceDetail
                      initialRecord={record}
                      cachePath={cachePath}
                      staleAfterMinutes={staleAfterMinutes}
                      onRefresh={handleRefresh}
                    />
                  }
                />

                <ActionPanel.Section title="Refresh">
                  <Action
                    title="Refresh All Services"
                    icon={Icon.ArrowClockwise}
                    shortcut={Keyboard.Shortcut.Common.Refresh}
                    onAction={() => handleRefresh()}
                  />
                  <Action
                    title={`Refresh ${record.displayName} Only`}
                    icon={Icon.RotateClockwise}
                    shortcut={{ modifiers: ["cmd", "shift"], key: "r" }}
                    onAction={() => handleRefresh(record.service)}
                  />
                </ActionPanel.Section>

                <ActionPanel.Section title="Inspect & Links">
                  <Action.OpenInBrowser
                    title="Open Usage Page"
                    url={record.usageUrl}
                    shortcut={Keyboard.Shortcut.Common.Open}
                  />
                  <Action.Push
                    title="View Raw Log / Debug Info"
                    icon={Icon.Terminal}
                    shortcut={{ modifiers: ["cmd"], key: "l" }}
                    target={<RawLogDetail record={record} cachePath={cachePath} />}
                  />
                  <Action.CopyToClipboard
                    title="Copy Usage Summary"
                    content={buildClipboardSummary(record)}
                    shortcut={Keyboard.Shortcut.Common.Copy}
                  />
                </ActionPanel.Section>

                <ActionPanel.Section title="Cache">
                  <Action.Open title="Open Cache JSON" target={cachePath} icon={Icon.Document} />
                  <Action.ShowInFinder title="Reveal Cache File in Finder" path={cachePath} />
                </ActionPanel.Section>
              </ActionPanel>
            }
          />
        );
      })}
    </List>
  );
}
