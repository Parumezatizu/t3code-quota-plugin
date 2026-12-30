# t3code-quota-plugin

DSH (`@laoyuehanni/dsh-token-usage`) スタイルのサブスクリプション残量リングゲージ＆ポップアップカードを、セルフホスト版 **T3 Code (`t3 serve` / Web・スマホブラウザ)** のチャット入力バーに統合する軽量拡張プラグインです。

**Codex (ChatGPT Plus / Pro)**・**Google Antigravity (Gemini / Claude & GPT 枠)**・**OpenCode Go (5-hour / Weekly / Monthly)**・**Gemini Web bridge (5-hour / Weekly)** の4種のサブスク残量とリセットまでのカウントダウンをリアルタイムに可視化します。

## 主な特徴 (Features)

- **DSH準拠のコンポーザー残量リング (`28x28px`)**: チャット入力欄のモデル選択チップ左隣に残量リングを常駐表示（残量 `>60%` 緑 / `20-60%` 黄 / `<20%` 赤）。
- **DSH準拠のコンポーザー下テレメトリバー＋コンテキスト内訳カード（クラウド＆ローカル両対応）**: チャット入力欄直下に枠なし 1 行フッターで **`turns · Decode / Prefill tok/s · トークン数 · Cache hit % · コンテキスト占有率リング`** を表示。`collector.py` が `t3-local-telemetry.json` を `client/` 直下へ原子的に書き出し、開いているスレッド／選択モデルに自動追従します。右端の `XX%` にホバー／クリックすると **System prompt / Tool definitions / Messages の 3 色セグメント内訳ポップオーバー** が開きます。
- **モデル自動追従＋ワンタップ切替**: 選択中のモデル（OpenCode Go系 / Codex系 / AntigravityのGemini枠・Claude&GPT枠 / Gemini Web bridge系）にリング表示が自動追従。ポップアップ下部のピル（`opencode-go` / `codex` / `antigravity` / `gemini-web` / `all`）からスマホでもワンタップで全サブスクの残量を一覧・切り替え可能。
- **軽量テレメトリループ**: `statev2.sqlite` および `-wal` の `mtime_ns`・ファイルサイズ変化時のみクエリを実行し、クエリ自体もウィンドウ関数＋`LEFT JOIN` の単一クエリに統合しています。ローカル LLM パネル連携は環境変数 `T3_LOCAL_PANEL_URL` 未設定時は無効化され、接続失敗時は指数バックオフ（既定 `2s` → 最大 `60s`）で不要な接続試行を抑止します。
- **スマホ / Tailscale 完全対応（同一オリジン配信）**: バックグラウンドデーモン (`t3-quota-bridge.service`) がトークンやメールアドレスを一切含まない表示専用 JSON (`t3-quota-snapshot.json` / `t3-local-telemetry.json`) を T3 Code の `client/` 直下へ原子的に書き出すため、追加ポート開放やCORS設定なしで5G/Tailscale越しのiPhone・Androidブラウザからそのまま動作。
- **React非干渉の `body` ポータル設計**: T3 Code本体のReact Fiberツリー（`#root` 内）へ異物DOMノードを挿入せず、`document.body` ポータル＋`visualViewport` クランプ＋モーダル/ドロワー重なり自動検知 (`elementFromPoint`) によりモバイル表示崩れやReact再描画エラーを防止。
- **セキュリティ対策**: ローカル HTTP ブリッジ (`QuotaBridgeHandler`) の CORS は `localhost` / loopback / RFC1918 / Tailscale (`100.64.0.0/10`) の Origin のみに制限し、`/refresh` にはクールダウン（既定 `15` 秒、超過時は HTTP `429` と `Retry-After`）を設けています。
- **T3公式 `HttpQuotaResponse v1` 同時対応**: `http://127.0.0.1:18793/t3-http-quota` で T3 Code 公式の `usageLimitSources` (`kind: "http"`) エンドポイントも同時に提供し、`Usage -> Limits` 画面や `/usage-limits` とも連携可能。
- **`t3 update` 自動追従**: T3 Code のランタイム更新で `~/.t3/runtime/versions/<new>/client/` が追加されても、自動でバックアップを取ったうえでウィジェットを引き継ぎ。

## 対応プロバイダと認証情報参照先

| プロバイダ | 取得枠 | 自動検出される認証ソース（読み取り専用） |
| :--- | :--- | :--- |
| **Codex** | `5-hour`, `Weekly` (+ Plan名) | `$CODEX_HOME/auth.json` (`~/.codex/auth.json`) または `~/.dsh/.credentials.yaml` |
| **Antigravity** | `Gemini` (`5-hour`, `Weekly`) / `Claude & GPT` (`5-hour`, `Weekly`) | `~/.t3/userdata/providers/antigravity/**/antigravity-oauth-token` または `~/.gemini/antigravity-cli/` (`agy usage --json` 経由) |
| **OpenCode Go** | `5-hour` (`rolling`), `Weekly`, `Monthly` | `$OPENCODE_GO_API_KEY`, `~/.dsh/.credentials.yaml`, または `~/.local/share/opencode/opencode.db` |
| **Gemini Web** (`probe_gemini_web`) | `5-hour` (`current`), `Weekly` (+ Plan名) | `$GEMINI_WEB_BRIDGE_CONFIG`（既定 `~/.gemini-web-bridge/config.json`）で指すローカル (`127.0.0.1` / `localhost` / `::1`) `gemini-web2api` 管理 API の `/api/accounts`（複数アカウント時は最も逼迫した枠を表示） |

## 配信ファイル (`client/`)

| ファイル | 説明 |
| :--- | :--- |
| `t3-quota-plugin.js` | コンポーザー残量リング・ポップアップ・テレメトリバー UI |
| `t3-quota-snapshot.json` | 認証情報を除去したサブスク残量スナップショット |
| `t3-local-telemetry.json` | `statev2.sqlite`（および任意設定のローカル LLM パネル）から収集したスレッド別・アクティブモデルのテレメトリ JSON |

## インストール (Installation)

Python 3.10+（標準ライブラリのみで動作、追加 `pip` パッケージ不要）および Linux `systemd --user` 環境に対応しています。

```bash
git clone https://github.com/Parumezatizu/t3code-quota-plugin.git
cd t3code-quota-plugin
./install.sh
```

`./install.sh` は稼働中の `t3code.service` を**再起動せず**に `t3-quota-bridge.service` を起動し、コンポーザーUIを配置します。ブラウザをリロードするだけでリングゲージが有効になります。

### T3標準 `Usage -> Limits` 画面への統合（任意・要T3再起動）

T3 Code 標準の `Usage -> Limits` および `/usage-limits` にも `HttpQuotaResponse v1` ソースとして登録する場合は、作業中のスレッドがないタイミングで以下を実行してください：

```bash
~/.t3/quota-plugin/apply-settings-and-restart.sh
```

## アンインストール / ロールバック (Uninstall)

```bash
./uninstall.sh
```

`client/index.html` から `data-t3-dsh-quota="1"` 属性を持つ本プラグインの `<script>` タグのみをピンポイントで除去するため、他の T3 プラグインが注入したタグは破壊されません。あわせて `t3-quota-plugin.js` / `t3-quota-snapshot.json` / `t3-local-telemetry.json`（および一時ファイル）を削除し、`t3-quota-bridge.service` を停止・無効化します（`t3code.service` の再起動は不要です）。

## 環境変数 (Configuration)

| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `T3CODE_HOME` | `~/.t3` | T3 Code のデータディレクトリ |
| `T3_QUOTA_PLUGIN_DIR` | `$T3CODE_HOME/quota-plugin` | プラグイン作業ディレクトリ |
| `T3_QUOTA_POLL_SEC` | `90` | バックグラウンド残量ポーリング間隔（秒） |
| `T3_QUOTA_REFRESH_COOLDOWN_SEC` | `15` | `/refresh` エンドポイントの最小再実行間隔（秒、超過時は HTTP `429`） |
| `T3_QUOTA_BIND_HOST` | `127.0.0.1` | ローカル `HttpQuotaResponse v1` サーバーのバインド先 |
| `T3_QUOTA_BIND_PORT` | `18793` | ローカル `HttpQuotaResponse v1` サーバーのポート |
| `T3_QUOTA_BIND_INSTANCE` | `acpRegistry_dsh` | `HttpQuotaResponse v1` で Codex / OpenCode Go に紐付ける `providerInstanceId` |
| `T3_QUOTA_GEMINI_WEB_INSTANCE` | `pi` | `HttpQuotaResponse v1` で Gemini Web に紐付ける `providerInstanceId` |
| `GEMINI_WEB_BRIDGE_CONFIG` | `~/.gemini-web-bridge/config.json` | `probe_gemini_web` が参照するブリッジ設定 JSON パス |
| `T3_LOCAL_POLL_SEC` | `2.0` | `t3-local-telemetry.json` 更新ループ間隔（秒） |
| `T3_LOCAL_BACKOFF_MAX_SEC` | `60.0` | ローカル LLM パネル接続失敗時の最大バックオフ秒数 |
| `T3_LOCAL_PANEL_URL` | （未設定＝無効） | ローカル LLM パネルのステータス JSON URL（任意・設定時のみポーリング） |
| `T3_LOCAL_PANEL_WEB_URL` | （未設定＝非表示） | コンテキストカード内「AI Panel ↗」のリンク先 URL（任意） |
| `T3_LOCAL_SLOTS_URL` | （未設定） | llama.cpp 互換 `/slots` URL（任意・モデル個別設定 `slotsUrl` が優先） |
| `T3_LOCAL_SLOTS_API_KEY` | （未設定） | `/slots` 呼び出し用 Bearer トークン（任意） |
| `T3_LOCAL_SLOTS_API_KEY_ENV` | （未設定） | `/slots` 用トークンを読み込む環境変数名（任意） |
| `T3_LOCAL_SLOTS_API_KEY_FILE` | （未設定） | `/slots` 用トークンを読み込む env/テキストファイルパス（任意） |
| `T3_LOCAL_DEFAULT_VRAM_TOTAL_MIB` | （未設定） | パネル応答に `vram_total_mib` がない場合の既定 VRAM 容量（MiB） |
| `T3_LOCAL_MODELS_CONFIG` | `$T3_QUOTA_PLUGIN_DIR/local-models.json` | ローカルモデル定義 JSON ファイルパス（任意） |

### ローカルモデル定義 JSON (`local-models.json`) の例

```json
{
  "models": [
    {
      "id": "my-local-model",
      "label": "Local Model",
      "match": ["my-local-model", "local-llm"],
      "context": 131072,
      "slotsUrl": "http://127.0.0.1:8080/slots",
      "apiKeyEnv": "MY_LOCAL_LLM_API_KEY",
      "apiKeyFile": "~/.config/my-local-llm.env",
      "modeLabels": {
        "vision": "Local Model (Vision)"
      }
    }
  ]
}
```

## テスト (Testing)

```bash
python3 -m unittest discover -v
python3 -m py_compile collector.py
bash -n install.sh uninstall.sh apply-settings-and-restart.sh
node --check t3-quota-plugin.js
```

## License

MIT