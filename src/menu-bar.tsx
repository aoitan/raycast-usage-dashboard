import { Icon, LaunchType, MenuBarExtra, environment, getPreferenceValues, launchCommand, open } from "@raycast/api";
import { useCallback, useEffect, useState } from "react";

import { parsePositiveInt, readUsageCache, resolveCachePath } from "./lib/cache";
import { runCollector } from "./lib/collector";
import { buildMenuBarTitle, formatPercent, formatRelativeTimeJa } from "./lib/format";
import type { ExtensionPreferences, ServiceUsageRecord } from "./types";

function formatServiceMenuTitle(record: ServiceUsageRecord): string {
  if (record.status === "error" && !record.sessionUsage && !record.weeklyUsage) {
    return `${record.displayName}: ${record.error?.code ?? "ERROR"}`;
  }
  const parts: string[] = [];
  if (record.sessionUsage) {
    parts.push(`5h ${formatPercent(record.sessionUsage.remainingPercent)}`);
  }
  if (record.weeklyUsage) {
    parts.push(`Wk ${formatPercent(record.weeklyUsage.remainingPercent)}`);
  }
  const reset = record.resetAt ? ` (${record.resetAt})` : "";
  const staleTag = record.status === "stale" ? " [STALE]" : "";
  return `${record.displayName}: ${parts.join(" / ")}${reset}${staleTag}`;
}

export default function MenuBarCommand() {
  const prefs = getPreferenceValues<ExtensionPreferences>();
  const cachePath = resolveCachePath(prefs.cacheFilePath);
  const staleAfterMinutes = parsePositiveInt(prefs.staleAfterMinutes, 60);
  const timeoutSeconds = parsePositiveInt(prefs.timeoutSeconds, 15);

  const [isLoading, setIsLoading] = useState(false);
  const [cacheState, setCacheState] = useState(() => readUsageCache(cachePath, staleAfterMinutes));

  const reloadCache = useCallback(() => {
    setCacheState(readUsageCache(cachePath, staleAfterMinutes));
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
      reloadCache();
      setIsLoading(false);
    }
  }, [cachePath, prefs.codexWorkdir, prefs.collectorScriptPath, reloadCache, timeoutSeconds]);

  useEffect(() => {
    const initial = readUsageCache(cachePath, staleAfterMinutes);
    setCacheState(initial);

    const needsBackgroundRefresh =
      environment.launchType === LaunchType.Background &&
      (!initial.exists || initial.ageMinutes === null || initial.ageMinutes >= 15);

    if (needsBackgroundRefresh) {
      void refreshInPlace();
    }
  }, [cachePath, refreshInPlace, staleAfterMinutes]);

  const services = cacheState.statusFile?.services ?? [];
  const menuTitle = buildMenuBarTitle(services);

  return (
    <MenuBarExtra icon={Icon.Gauge} title={menuTitle} isLoading={isLoading} tooltip="AI Subscription Usage">
      <MenuBarExtra.Section title="Subscription Quotas">
        {services.length === 0 ? (
          <MenuBarExtra.Item title="キャッシュなし — Refresh Now を実行してください" />
        ) : (
          services.map((record) => (
            <MenuBarExtra.Item
              key={record.service}
              title={formatServiceMenuTitle(record)}
              icon={record.status === "error" ? Icon.XMarkCircle : Icon.CheckCircle}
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
