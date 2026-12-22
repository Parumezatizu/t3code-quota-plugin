# t3code-quota-plugin

DSH (`@laoyuehanni/dsh-token-usage`) スタイルのサブスクリプション残量リングゲージ＆ポップアップカードを、セルフホスト版 **T3 Code (`t3 serve` / Web・スマホブラウザ)** のチャット入力バーに統合する軽量拡張プラグインです。

**Codex (ChatGPT Plus / Pro)**・**Google Antigravity (Gemini / Claude & GPT 枠)**・**OpenCode Go (5-hour / Weekly / Monthly)** の3種のサブスク残量とリセットまでのカウントダウンをリアルタイムに可視化します。

## 主な特徴 (Features)

- **DSH準拠のコンポーザー残量リング (`28x28px`)**: チャット入力欄のモデル選択チップ左隣に残量リングを常駐表示（残量 `>60%` 緑 / `20-60%` 黄 / `<20%` 赤）。
- **DSH準拠のコンポーザー下テレメトリバー＋コンテキスト内訳カード（クラウド＆ローカル両対応）**: チャット入力欄直下に枠なし 1 行フッターで **`turns · Decode / Prefill tok/s · トークン数 · Cache hit % · 0.00¥ · コンテキスト占有率リング`** を表示。開いているスレッド／選択モデルに自動追従し、右端の `XX%` にホバー／クリックすると **System prompt / Tool definitions / Messages の 3 色セグメント内訳ポップオーバー** が開きます。
- **モデル自動追従＋ワンタップ切替**: 選択中のモデル（OpenCode Go系 / Codex系 / AntigravityのGemini枠・Claude&GPT枠）にリング表示が自動追従。ポップアップ下部のピル（`opencode-go` / `codex` / `antigravity` / `all`）からスマホでもワンタップで全サブスクの残量を一覧・切り替え可能。
- **スマホ / Tailscale 完全対応（同一オリジン配信）**: バックグラウンドデーモン (`t3-quota-bridge.service`) がトークンやメールアドレスを一切含まない表示専用JSON (`t3-quota-snapshot.json`) を T3 Code の `client/` 直下へ原子的に書き出すため、追加ポート開放やCORS設定なしで5G/Tailscale越しのiPhone・Androidブラウザからそのまま動作。
- **React非干渉の `body` ポータル設計**: T3 Code本体のReact Fiberツリー（`#root` 内）へ異物DOMノードを挿入せず、`document.body` ポータル＋`visualViewport` クランプ＋モーダル/ドロワー重なり自動検知 (`elementFromPoint`) によりモバイル表示崩れやReact再描画エラーを防止。
- **T3公式 `HttpQuotaResponse v1` 同時対応**: `http://127.0.0.1:18793/t3-http-quota` で T3 Code 公式の `usageLimitSources` (`kind: "http"`) エンドポイントも同時に提供し、`Usage -> Limits` 画面や `/usage-limits` とも連携可能。
- **`t3 update` 自動追従**: T3 Code のランタイム更新で `~/.t3/runtime/versions/<new>/client/` が追加されても、自動でバックアップを取ったうえでウィジェットを引き継ぎ。

## 対応プロバイダと認証情報参照先

| プロバイダ | 取得枠 | 自動検出される認証ソース（読み取り専用） |
| :--- | :--- | :--- |
| **Codex** | `5-hour`, `Weekly` (+ Plan名) | `$CODEX_HOME/auth.json` (`~/.codex/auth.json`) または `~/.dsh/.credentials.yaml` |
| **Antigravity** | `Gemini` (`5-hour`, `Weekly`) / `Claude & GPT` (`5-hour`, `Weekly`) | `~/.t3/userdata/providers/antigravity/**/antigravity-oauth-token` または `~/.gemini/antigravity-cli/` (`agy usage --json` 経由) |
| **OpenCode Go** | `5-hour` (`rolling`), `Weekly`, `Monthly` | `$OPENCODE_GO_API_KEY`, `~/.dsh/.credentials.yaml`, または `~/.local/share/opencode/opencode.db` |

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

バックアップから元の `client/index.html` を復元し、`t3-quota-bridge.service` を停止・無効化します（`t3code.service` の再起動は不要です）。

## 環境変数 (Configuration)

| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `T3CODE_HOME` | `~/.t3` | T3 Code のデータディレクトリ |
| `T3_QUOTA_POLL_SEC` | `90` | バックグラウンド残量ポーリング間隔（秒） |
| `T3_QUOTA_BIND_HOST` | `127.0.0.1` | ローカル `HttpQuotaResponse v1` サーバーのバインド先 |
| `T3_QUOTA_BIND_PORT` | `18793` | ローカル `HttpQuotaResponse v1` サーバーのポート |
| `T3_QUOTA_BIND_INSTANCE` | `acpRegistry_dsh` | `HttpQuotaResponse v1` で紐付ける `providerInstanceId` |
| `T3_LOCAL_PANEL_URL` | `http://127.0.0.1:18097/api/status` | ローカル LLM パネルのステータス JSON URL（任意・ローカルモデル実測用） |
| `T3_LOCAL_PANEL_WEB_URL` | `http://127.0.0.1:18097/` | コンテキストカード内「AI Panel ↗」のリンク先 URL（任意） |
| `T3_MUSE_SLOTS_URL` | `http://127.0.0.1:18096/slots` | llama.cpp `/slots` URL（任意・リアルタイムスロット使用量取得用） |

## License

MIT
