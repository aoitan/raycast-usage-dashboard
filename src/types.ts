export type ServiceId = "claude" | "codex" | "gemini";
export type ServiceStatus = "ok" | "stale" | "error";

export interface UsageBucket {
  label: string;
  usedPercent: number;
  remainingPercent: number;
  resetAt: string | null;
  resetAtRaw?: string | null;
  updatedAt?: string | null;
  stale?: boolean;
  detail?: string;
}

export interface ExtraQuotaBucket extends UsageBucket {
  group: string;
}

export type ServiceErrorCode =
  | "CLI_NOT_FOUND"
  | "AUTH_REQUIRED"
  | "TRUST_PROMPT"
  | "TIMEOUT"
  | "RATE_LIMIT_UNAVAILABLE"
  | "PARSE_ERROR"
  | "EXECUTION_ERROR";

export interface ServiceError {
  code: ServiceErrorCode;
  message: string;
}

export interface ServiceUsageRecord {
  service: ServiceId;
  displayName: string;
  sourceCli: string;
  plan: string | null;
  status: ServiceStatus;
  sessionUsage: UsageBucket | null;
  weeklyUsage: UsageBucket | null;
  extraQuotas: ExtraQuotaBucket[];
  resetAt: string | null;
  resetAtRaw?: string | null;
  updatedAt: string | null;
  lastAttemptAt: string;
  error: ServiceError | null;
  usageUrl: string;
  rawSnippet: string;
}

export interface UsageStatusFile {
  schemaVersion: number;
  generatedAt: string;
  collectorDurationMs: number;
  services: ServiceUsageRecord[];
}

export interface ExtensionPreferences {
  cacheFilePath?: string;
  collectorScriptPath?: string;
  codexWorkdir?: string;
  staleAfterMinutes?: string;
  timeoutSeconds?: string;
}
