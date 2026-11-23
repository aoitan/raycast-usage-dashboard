# AI Usage Dashboard (Raycast Extension)

macOS の Raycast 上で、サブスクリプション契約している **Claude** / **ChatGPT (Codex)** / **Gemini (Antigravity)** の利用枠（残量・使用率・リセット時刻）を一括確認するためのダッシュボード拡張機能です。

MacBook Air（ノッチあり）でメニューバーアイコンが隠れやすい環境でも、`Cmd + Space`（または Raycast ホットキー）から即座に全サービスの残量を確認できます。

## アーキテクチャ

Raycast 起動時のレスポンス速度と安定性を両立するため、**データ収集層（Collector）** と **表示層（Raycast UI）** を分離しています。

```text
[ローカル CLI 群 (PTY)]
  ├─ claude (/usage)
  ├─ codex (/status)
  └─ agy (/usage)
         │
         ▼  並列実行・VT100画面描画・ANSI除去・秘匿情報マスク
[collector/collect_usage.py]
         │
         ▼  原子的書き込み (0600)
[~/.cache/ai-usage/status.json]
         │
         ▼  高速読み込み
[Raycast Extension (src/index.tsx, src/menu-bar.tsx)]
```

### キャッシュスキーマ (`~/.cache/ai-usage/status.json`)

各サービスは `services` 配列内に以下の構造で保持されます。1サービスの取得に失敗しても全体を落とさず、前回データがある場合は `status: "stale"` として前回値を維持し、ない場合は `status: "error"` とエラー概要を保持します。

```json
{
  "schemaVersion": 1,
  "generatedAt": "2026-11-23T15:59:25Z",
  "collectorDurationMs": 4744,
  "services": [
    {
      "service": "codex",
      "displayName": "ChatGPT (Codex)",
      "sourceCli": "codex",
      "plan": "Plus",
      "status": "ok",
      "sessionUsage": {
        "label": "5h limit",
        "usedPercent": 65.0,
        "remainingPercent": 35.0,
        "resetAt": "02:00"
      },
      "weeklyUsage": {
        "label": "Weekly limit",
        "usedPercent": 48.0,
        "remainingPercent": 52.0,
        "resetAt": "17:55 on 26 Nov"
      },
      "extraQuotas": [],
      "resetAt": "02:00",
      "updatedAt": "2026-11-23T15:59:25Z",
      "lastAttemptAt": "2026-11-23T15:59:25Z",
      "error": null,
      "usageUrl": "https://chatgpt.com/codex/settings/usage",
      "rawSnippet": "..."
    }
  ]
}
```

## 対象サービスと実機 CLI 仕様

| サービス (`service`) | 使用 CLI | コマンド | 備考・実機確認済み仕様 |
| --- | --- | --- | --- |
| **Claude Code** (`claude`) | `claude` | `auth status` + `/usage` | `claude auth status` で未ログインを検出した場合は PTY を待たず即座に `AUTH_REQUIRED` を返し、`claude auth login` 案内と Web ページ・手動登録フォールバックを提示します。 |
| **ChatGPT (Codex)** (`codex`) | `codex` | `/status` | 起動時の共有デーモン競合・更新プロンプト回避のため `--no-alt-screen --no-daemon -c check_for_update_on_startup=false` を付与します。未信頼ディレクトリの確認プロンプトが出た場合は自動承認せず `TRUST_PROMPT` として安全停止します。 |
| **Gemini (Antigravity)** (`gemini`) | `agy` | `/usage` | `gemini-cli` のサブスク廃止に伴い Antigravity CLI (`agy`) を使用します。`GEMINI MODELS` の 5時間枠・週次枠を主指標とし、`CLAUDE AND GPT MODELS` / `GEMINI 4 ARGON` 等は `extraQuotas` に格納します。 |

## セキュリティとプライバシー

- 認証トークンやアカウントパスワードをリポジトリ内・キャッシュ内に保存しません。
- `rawSnippet` には `collector/vt_screen.py` の `sanitize_snippet` により、メールアドレス (`[redacted-email]`)、APIキー/JWT (`[redacted-token]`)、Workspace/Session UUID (`[redacted-id]`) をマスクした上で保存します。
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
- **Codex Working Directory (Optional)**: Codex CLI 実行時の信頼済み作業ディレクトリ
- **Stale Threshold (Minutes)**: 古いキャッシュとみなす経過時間（既定 `60` 分）
- **CLI Timeout (Seconds)**: 各 CLI の PTY タイムアウト秒数（既定 `15` 秒）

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

各 CLI のアップデートにより TUI の表示文言が変わった場合は、以下の手順で安全に修正できます。

1. Raycast 上で該当サービスを選び `Cmd + L`（View Raw Log）で実際の VT100 描画テキストを確認します。
2. 確認した文字列を [collector/tests/test_parsers.py](collector/tests/test_parsers.py) に新しいテストケースとして追加します。
3. [collector/parsers.py](collector/parsers.py)（必要であれば [collector/collect_usage.py](collector/collect_usage.py) の `done_pred` / `ready_pred`）を修正します。
4. テストとビルドを実行してバンドル側にも反映します:

```bash
npm test
npm run typecheck
npm run lint
npm run build
npm run build:raycast
```

## テスト・検証コマンド一覧

- `npm test`: Python ユニットテスト（24件）+ TypeScript ユニットテスト（7件）を一括実行
- `npm run typecheck`: `tsc --noEmit` による型チェック
- `npm run lint`: ESLint + Prettier チェック（ローカル検証）
- `npm run lint:store`: Raycast Store 提出用フル検証（公開時は `package.json` の `author` を自身の Raycast ユーザー名に変更してください）
- `npm run build`: `dist/` へのビルド
