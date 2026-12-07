# AI Usage Dashboard (Raycast Extension)

macOS の Raycast 上で、サブスクリプション契約している **Claude** / **ChatGPT (Codex)** / **Gemini (Antigravity)** の利用枠（残量・使用率・リセット時刻）を一括確認するためのダッシュボード拡張機能です。

MacBook Air（ノッチあり）でメニューバーアイコンが隠れやすい環境でも、`Cmd + Space`（または Raycast ホットキー）から即座に全サービスの残量を確認できます。

## アーキテクチャ

Raycast 起動時のレスポンス速度と安定性を両立するため、**非 PTY データ収集層（Collector）** と **表示層（Raycast UI）** を分離しています。対話端末（PTY）や作業ディレクトリへの暗黙アクセスは行いません。

```text
[ローカル CLI 群 (非 PTY)]
  ├─ claude -p "/usage" --output-format json --no-session-persistence
  ├─ codex app-server (stdio JSON-RPC: account/rateLimits/read)
  └─ agy -p "/usage" (非 TTY TSV 出力)
         │
         ▼  並列実行・ANSI除去・秘匿情報マスク・時刻正規化
[collector/collect_usage.py]
         │
         ▼  flock 排他・原子的書き込み (0600)
[~/.cache/ai-usage/status.json]
         │
         ▼  高速読み込み・鮮度判定・動的カウントダウン
[Raycast Extension (src/index.tsx, src/menu-bar.tsx)]
```

### キャッシュスキーマ (`~/.cache/ai-usage/status.json`)

各サービスは `services` 配列内に以下の構造で保持されます。1サービスの取得に失敗しても全体を落とさず、前回データがある場合は `status: "stale"` として前回値を維持し、ない場合は `status: "error"` とエラー概要を保持します。

```json
{
  "schemaVersion": 1,
  "generatedAt": "2026-11-25T13:50:00Z",
  "collectorDurationMs": 2100,
  "services": [
    {
      "service": "codex",
      "displayName": "ChatGPT (Codex)",
      "sourceCli": "codex",
      "plan": "Plus",
      "status": "ok",
      "sessionUsage": {
        "label": "5h limit",
        "usedPercent": 7.0,
        "remainingPercent": 93.0,
        "resetAt": "2026-11-26T02:18:27+09:00",
        "resetAtRaw": "2026-11-26T02:18:27+09:00"
      },
      "weeklyUsage": {
        "label": "Weekly limit",
        "usedPercent": 55.0,
        "remainingPercent": 45.0,
        "resetAt": "2026-11-26T16:35:00+09:00",
        "resetAtRaw": "2026-11-26T16:35:00+09:00"
      },
      "extraQuotas": [],
      "resetAt": "2026-11-26T02:18:27+09:00",
      "updatedAt": "2026-11-25T13:50:00Z",
      "lastAttemptAt": "2026-11-25T13:50:00Z",
      "error": null,
      "usageUrl": "https://chatgpt.com/codex/settings/usage",
      "rawSnippet": "..."
    }
  ]
}
```

## 対象サービスと実機 CLI 仕様

| サービス (`service`) | 使用 CLI | 取得方式 | 備考・実機確認済み仕様 |
| --- | --- | --- | --- |
| **Claude Code** (`claude`) | `claude` | `auth status` + `-p "/usage" --output-format json --no-session-persistence` | `claude auth status` で未ログインを検出した場合は即座に `AUTH_REQUIRED` を返します（Raycast 環境で不足しがちな `USER`/`LOGNAME` も自動補完）。`What's contributing to your usage?` 以降の診断行は抽出・保存対象外とします。 |
| **ChatGPT (Codex)** (`codex`) | `codex` | `codex app-server` (`initialize` → `initialized` → `account/rateLimits/read`) | stdin/stdout の JSON-RPC で直接レート制限と Unix 秒のリセット時刻を取得します。`TRUST_PROMPT` 回避や作業ディレクトリ指定は不要です。 |
| **Gemini (Antigravity)** (`gemini`) | `agy` | `agy -p "/usage"` | 非 TTY 実行時の TSV 出力を解析し、`GEMINI MODELS` の 5時間枠・週次枠を主指標、`CLAUDE AND GPT MODELS` 等を `extraQuotas` に格納します。未使用枠のエポック 0 (`1970-01-01T00:00:00Z`) は `Quota available`（リセット不要）として扱います。 |

## セキュリティとプライバシー

- 認証トークンやアカウントパスワードをリポジトリ内・キャッシュ内に保存しません。
- 他アプリの作業ディレクトリや `~/.claude.json` の信頼設定へ触れず、`cwd="/"` の非 PTY で完結します。
- `rawSnippet` には `collector/sanitizer.py` の `sanitize_snippet` により、メールアドレス (`[redacted-email]`)、APIキー/JWT (`[redacted-token]`)、Workspace/Session UUID (`[redacted-id]`) をマスクした上で保存します。
- `~/.cache/ai-usage/status.json` はパーミッション `0600`（所有者のみ読み書き可）で原子的に書き込みます。

## セットアップとローカル動作確認

### 1. 依存関係のインストールと初回データ収集

```bash
cd ~/workspace/raycast-usage-dashboard
npm install
npm run collect
```

### 2. ビルドと Raycast へのローカル登録

ワークスペース内 `dist/` へのビルド検証:

```bash
npm run build
```

**初回登録（必須）**:
`ray build`（`npm run build:raycast`）は `~/.config/raycast/extensions/ai-usage-dashboard` にファイルを出力するだけで、Raycast 本体への登録通知を送信しません。初回は必ず `npm run dev`（`ray develop`）を実行して `built extension successfully` が表示されたことを確認してから `Ctrl+C` で終了してください（または Raycast を開いて **「Import Extension」** を実行し、このリポジトリディレクトリ `/Users/<ユーザー名>/workspace/raycast-usage-dashboard` を選択してください）。

```bash
npm run dev
```

一度 Raycast に登録した後は、通常の最適化ビルド更新に `npm run build:raycast` も利用できます:

```bash
npm run build:raycast
```

登録後、Raycast を開いて **「AI Usage Dashboard」** または **「AI Usage Menu Bar」** を検索して起動できます。

> **注意 (Claude Code が未ログインの場合)**:
> ターミナルで `claude auth login` を実行してログインするか、Web Usage ページ (`Cmd+O`) で確認した値を以下の手動登録コマンドでキャッシュに書き込めます（他サービスのデータは保持されます）。
>
> ```bash
> python3 collector/collect_usage.py --set-manual claude --session-used 28 --weekly-used 41 --reset-at "in 3h" --plan "Claude Pro"
> ```

## Raycast 上の操作・設定

### 主なアクション・ショートカット

- `Enter` / `Esc`: 選択したサービスの個別詳細画面を開く / 一覧へ戻る
- `Cmd + R`: 全サービスの利用枠を再取得（Collector 再実行）
- `Cmd + Shift + R`: 選択中のサービスのみ再取得
- `Cmd + O`: 選択中サービスの公式 Web Usage ページをブラウザで開く
- `Cmd + L`: Raw Log（ANSI除去・秘匿情報マスク済みスニペット）とエラー詳細を確認
- `Cmd + C`: 利用枠サマリーをクリップボードにコピー

### Preferences（拡張機能設定）

- **Cache File Path**: 既定値は `~/.cache/ai-usage/status.json`
- **Collector Script Path (Optional)**: 空欄時は拡張機能バンドル内の `assets/collector/collect_usage.py` を自動使用
- **Stale Threshold (Minutes)**: 古いキャッシュとみなす経過時間（既定 `60` 分）
- **CLI Timeout (Seconds)**: 各 CLI のタイムアウト秒数（既定 `15` 秒）

## 定期自動更新の設定

以下のいずれかでバックグラウンド更新できます。

### 方法 A: Raycast Menu Bar コマンド（推奨・簡単）

`AI Usage Menu Bar` コマンドを有効化すると、`package.json` の `interval: "15m"` に基づきバックグラウンド起動時に15分以上経過していれば自動で Collector を実行します。ノッチでメニューバーが見えない場合も、メインの `AI Usage Dashboard` が常に新鮮なキャッシュを表示できます。

### 方法 B: macOS `launchd` を使う

1. [docs/com.local.ai-usage-collector.plist.example](docs/com.local.ai-usage-collector.plist.example) を `~/Library/LaunchAgents/com.local.ai-usage-collector.plist` にコピーし、`YOUR_USERNAME` を自身のユーザー名に置換します。
2. 登録して起動します:

```bash
launchctl load -w ~/Library/LaunchAgents/com.local.ai-usage-collector.plist
```

## パーサの調整方法（CLI 出力フォーマット変更時）

各 CLI のアップデートにより出力仕様が変わった場合は、以下の手順で安全に修正できます。

1. Raycast 上で該当サービスを選び `Cmd + L`（View Raw Log）で実際の出力スニペットを確認します。
2. 確認した文字列・JSON 例を [collector/tests/test_parsers.py](collector/tests/test_parsers.py) に新しいテストケースとして追加します。
3. [collector/parsers.py](collector/parsers.py)（必要であれば [collector/collect_usage.py](collector/collect_usage.py)）を修正します。
4. テストとビルドを実行してバンドル側にも反映します:

```bash
npm test
npm run typecheck
npm run lint
npm run build
npm run build:raycast
```

## テスト・検証コマンド一覧

- `npm test`: Python ユニットテスト + TypeScript ユニットテストを一括実行
- `npm run typecheck`: `tsc --noEmit` による型チェック
- `npm run lint`: ESLint + Prettier チェック（ローカル検証）
- `npm run lint:store`: Raycast Store 提出用フル検証（公開時は `package.json` の `author` を自身の Raycast ユーザー名に変更してください）
- `npm run build`: `dist/` へのビルド

## ライセンス

[MIT](LICENSE)
