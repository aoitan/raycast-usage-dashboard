import { Action, ActionPanel, Detail, Icon, Keyboard } from "@raycast/api";
import { useCallback, useState } from "react";

import { RawLogDetail } from "./RawLogDetail";
import type { CacheReadResult } from "../lib/cache";
import {
  buildClipboardSummary,
  buildServiceDetailMarkdown,
  formatLocalTimestamp,
  formatPercent,
  formatRelativeTimeJa,
  formatResetDisplay,
  getStatusBadgeLabel,
} from "../lib/format";
import type { ServiceId, ServiceUsageRecord } from "../types";

interface ServiceDetailProps {
  initialRecord: ServiceUsageRecord;
  cachePath: string;
  staleAfterMinutes: number;
  onRefresh: (service?: ServiceId) => Promise<CacheReadResult>;
}

export function ServiceDetail({ initialRecord, cachePath, staleAfterMinutes, onRefresh }: ServiceDetailProps) {
  const [record, setRecord] = useState<ServiceUsageRecord>(initialRecord);
  const [isRefreshing, setIsRefreshing] = useState(false);

  const handleDetailRefresh = useCallback(
    async (service?: ServiceId) => {
      setIsRefreshing(true);
      try {
        const nextCache = await onRefresh(service);
        const updated = nextCache.statusFile?.services.find((item) => item.service === record.service);
        if (updated) {
          setRecord(updated);
        }
      } finally {
        setIsRefreshing(false);
      }
    },
    [onRefresh, record.service],
  );

  return (
    <Detail
      isLoading={isRefreshing}
      navigationTitle={record.displayName}
      markdown={buildServiceDetailMarkdown(record, staleAfterMinutes)}
      metadata={
        <Detail.Metadata>
          <Detail.Metadata.Label title="Status" text={getStatusBadgeLabel(record, staleAfterMinutes)} />
          <Detail.Metadata.Label title="Plan" text={record.plan ?? "-"} />
          <Detail.Metadata.Label title="Source CLI" text={record.sourceCli} />
          {record.sessionUsage && (
            <Detail.Metadata.Label
              title={record.sessionUsage.label}
              text={`${formatPercent(record.sessionUsage.remainingPercent)} left (${formatPercent(record.sessionUsage.usedPercent)} used)${record.sessionUsage.stale ? " [Stale]" : ""}`}
            />
          )}
          {record.weeklyUsage && (
            <Detail.Metadata.Label
              title={record.weeklyUsage.label}
              text={`${formatPercent(record.weeklyUsage.remainingPercent)} left (${formatPercent(record.weeklyUsage.usedPercent)} used)${record.weeklyUsage.stale ? " [Stale]" : ""}`}
            />
          )}
          <Detail.Metadata.Label title="Reset" text={formatResetDisplay(record.resetAt, record.resetAtRaw)} />
          <Detail.Metadata.Separator />
          <Detail.Metadata.Label
            title="Updated At"
            text={
              record.updatedAt
                ? `${formatRelativeTimeJa(record.updatedAt)} (${formatLocalTimestamp(record.updatedAt)})`
                : "未取得"
            }
          />
          <Detail.Metadata.Label title="Last Attempt" text={formatLocalTimestamp(record.lastAttemptAt)} />
          <Detail.Metadata.Label title="Cache File" text={cachePath} />
        </Detail.Metadata>
      }
      actions={
        <ActionPanel>
          <ActionPanel.Section title="Refresh">
            <Action
              title={`Refresh ${record.displayName} Only`}
              icon={Icon.RotateClockwise}
              shortcut={{ modifiers: ["cmd", "shift"], key: "r" }}
              onAction={() => void handleDetailRefresh(record.service)}
            />
            <Action
              title="Refresh All Services"
              icon={Icon.ArrowClockwise}
              shortcut={Keyboard.Shortcut.Common.Refresh}
              onAction={() => void handleDetailRefresh()}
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
              content={buildClipboardSummary(record, staleAfterMinutes)}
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
}
