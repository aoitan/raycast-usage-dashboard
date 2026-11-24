import { Icon, LaunchType, MenuBarExtra, environment, getPreferenceValues, launchCommand, open } from "@raycast/api";
import { useCallback, useEffect, useState } from "react";

import { type CacheReadResult, parsePositiveInt, readUsageCacheAsync, resolveCachePath } from "./lib/cache";
import { runCollector } from "./lib/collector";
import {
  buildMenuBarTitle,
  formatPercent,
  formatRelativeTimeJa,
  formatResetCompact,
  getEffectiveServiceStatus,
} from "./lib/format";
import type { ExtensionPreferences, ServiceUsageRecord } from "./types";

function formatServiceMenuTitle(record: ServiceUsageRecord, staleAfterMinutes: number): string {
  const effectiveStatus = getEffectiveServiceStatus(record, staleAfterMinutes);
  if (effectiveStatus === "error" && !record.sessionUsage && !record.weeklyUsage) {
    return `${record.displayName}: ${record.error?.code ?? "ERROR"}`;
  }
  const parts: string[] = [];
  if (record.sessionUsage) {
    parts.push(`5h ${formatPercent(record.sessionUsage.remainingPercent)}`);
  }
  if (record.weeklyUsage) {
    parts.push(`Wk ${formatPercent(record.weeklyUsage.remainingPercent)}`);
  }
  const resetStr = formatResetCompact(record.resetAt, record.resetAtRaw);
  const reset = resetStr ? ` (${resetStr})` : "";
  const staleTag = effectiveStatus === "stale" ? " [STALE]" : "";
  return `${record.displayName}: ${parts.join(" / ")}${reset}${staleTag}`;
}

function getServiceMenuIcon(record: ServiceUsageRecord, staleAfterMinutes: number): Icon {
  const effectiveStatus = getEffectiveServiceStatus(record, staleAfterMinutes);
  if (effectiveStatus === "error") {
    return Icon.XMarkCircle;
  }
  if (effectiveStatus === "stale") {
    return Icon.Clock;
  }
  return Icon.CheckCircle;
}

export default function MenuBarCommand() {
  const prefs = getPreferenceValues<ExtensionPreferences>();
  const cachePath = resolveCachePath(prefs.cacheFilePath);
  const staleAfterMinutes = parsePositiveInt(prefs.staleAfterMinutes, 60);
  const timeoutSeconds = parsePositiveInt(prefs.timeoutSeconds, 15);

  const [isLoading, setIsLoading] = useState(true);
  const [cacheState, setCacheState] = useState<CacheReadResult>({
    exists: true,
    cachePath,
    statusFile: null,
    parseError: null,
    isCacheStale: false,
    ageMinutes: null,
  });

  const reloadCache = useCallback(async () => {
    const next = await readUsageCacheAsync(cachePath, staleAfterMinutes);
    setCacheState(next);
    return next;
  }, [cachePath, staleAfterMinutes]);

  const refreshInPlace = useCallback(async () => {
    setIsLoading(true);
    try {
      await runCollector({
        cachePath,
        timeoutSeconds,
        collectorScriptPath: prefs.collectorScriptPath,
        codexWorkdir: prefs.codexWorkdir,
      });
    } catch {
      // Keep existing cached values visible in the menu bar on failure.
    } finally {
      await reloadCache();
      setIsLoading(false);
    }
  }, [cachePath, prefs.codexWorkdir, prefs.collectorScriptPath, reloadCache, timeoutSeconds]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const initial = await readUsageCacheAsync(cachePath, staleAfterMinutes);
        if (cancelled) {
          return;
        }
        setCacheState(initial);

        const needsBackgroundRefresh =
          environment.launchType === LaunchType.Background &&
          (!initial.exists || Boolean(initial.parseError) || initial.ageMinutes === null || initial.ageMinutes >= 15);

        if (needsBackgroundRefresh) {
          await refreshInPlace();
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [cachePath, refreshInPlace, staleAfterMinutes]);

  const services = cacheState.statusFile?.services ?? [];
  const menuTitle = cacheState.parseError ? "AI !" : buildMenuBarTitle(services, staleAfterMinutes);

  return (
    <MenuBarExtra icon={Icon.Gauge} title={menuTitle} isLoading={isLoading} tooltip="AI Subscription Usage">
      <MenuBarExtra.Section title="Subscription Quotas">
        {cacheState.parseError ? (
          <MenuBarExtra.Item
            title="キャッシュ不正 — Refresh All Services で復旧してください"
            icon={Icon.ExclamationMark}
            onAction={() => void refreshInPlace()}
          />
        ) : services.length === 0 ? (
          <MenuBarExtra.Item title="キャッシュなし — Refresh Now を実行してください" />
        ) : (
          services.map((record) => (
            <MenuBarExtra.Item
              key={record.service}
              title={formatServiceMenuTitle(record, staleAfterMinutes)}
              icon={getServiceMenuIcon(record, staleAfterMinutes)}
              onAction={() => open(record.usageUrl)}
            />
          ))
        )}
      </MenuBarExtra.Section>

      <MenuBarExtra.Section title="Actions">
        <MenuBarExtra.Item
          title="Open AI Usage Dashboard"
          icon={Icon.AppWindowList}
          onAction={() => launchCommand({ name: "index", type: LaunchType.UserInitiated })}
        />
        <MenuBarExtra.Item
          title="Refresh All Services"
          icon={Icon.ArrowClockwise}
          onAction={() => void refreshInPlace()}
        />
        <MenuBarExtra.Item title={`最終更新: ${formatRelativeTimeJa(cacheState.statusFile?.generatedAt ?? null)}`} />
      </MenuBarExtra.Section>
    </MenuBarExtra>
  );
}
