import { Action, ActionPanel, Detail, Icon } from "@raycast/api";

import { formatLocalTimestamp } from "../lib/format";
import type { ServiceUsageRecord } from "../types";

interface RawLogDetailProps {
  record: ServiceUsageRecord;
  cachePath: string;
}

export function RawLogDetail({ record, cachePath }: RawLogDetailProps) {
  const snippet = record.rawSnippet?.trim() ? record.rawSnippet : "(no raw snippet captured)";
  const markdownParts: string[] = [`# ${record.displayName} — Raw Log & Debug Info`, ""];

  if (record.error) {
    markdownParts.push(`## エラー概要: \`${record.error.code}\``);
    markdownParts.push(record.error.message);
    markdownParts.push("");
  }

  markdownParts.push("## 取得情報");
  markdownParts.push(`- **Status**: \`${record.status}\``);
  markdownParts.push(`- **Source CLI**: \`${record.sourceCli}\``);
  markdownParts.push(`- **Plan**: ${record.plan ?? "-"}`);
  markdownParts.push(`- **Updated At**: ${formatLocalTimestamp(record.updatedAt)}`);
  markdownParts.push(`- **Last Attempt**: ${formatLocalTimestamp(record.lastAttemptAt)}`);
  markdownParts.push(`- **Cache File**: \`${cachePath}\``);
  markdownParts.push("");
  markdownParts.push("## 生テキストスニペット (ANSI除去・秘匿情報マスク済)");
  markdownParts.push("```text");
  markdownParts.push(snippet);
  markdownParts.push("```");

  return (
    <Detail
      navigationTitle={`${record.displayName} Raw Log`}
      markdown={markdownParts.join("\n")}
      actions={
        <ActionPanel>
          <Action.CopyToClipboard title="Copy Raw Log" content={snippet} icon={Icon.Clipboard} />
          <Action.OpenInBrowser title="Open Usage Page" url={record.usageUrl} />
          <Action.ShowInFinder title="Reveal Cache File in Finder" path={cachePath} />
        </ActionPanel>
      }
    />
  );
}
