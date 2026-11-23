/// <reference types="@raycast/api">

/* 🚧 🚧 🚧
 * This file is auto-generated from the extension's manifest.
 * Do not modify manually. Instead, update the `package.json` file.
 * 🚧 🚧 🚧 */

/* eslint-disable @typescript-eslint/ban-types */

type ExtensionPreferences = {
  /** Cache File Path - Path to the collector output status.json file */
  "cacheFilePath": string,
  /** Collector Script Path (Optional) - Override path to collect_usage.py; leave blank to use the bundled collector */
  "collectorScriptPath"?: string,
  /** Codex Working Directory (Optional) - Trusted folder path passed to Codex CLI when refreshing */
  "codexWorkdir"?: string,
  /** Stale Threshold (Minutes) - Mark cached data as stale if older than this many minutes */
  "staleAfterMinutes": string,
  /** CLI Timeout (Seconds) - Per-CLI PTY timeout in seconds during refresh */
  "timeoutSeconds": string
}

/** Preferences accessible in all the extension's commands */
declare type Preferences = ExtensionPreferences

declare namespace Preferences {
  /** Preferences accessible in the `index` command */
  export type Index = ExtensionPreferences & {}
  /** Preferences accessible in the `menu-bar` command */
  export type MenuBar = ExtensionPreferences & {}
}

declare namespace Arguments {
  /** Arguments passed to the `index` command */
  export type Index = {}
  /** Arguments passed to the `menu-bar` command */
  export type MenuBar = {}
}

