# NetPrintConnect

AIエージェントおよびCLI向けの日本のコンビニプリント（ネットワークプリント / ネットプリント）ヘッドレス非公式連携ツール。

会員登録不要のゲスト登録機能を用いて、PDFや画像ファイルをヘッドレスブラウザから自動アップロードし、マルチコピー機用の予約番号・ユーザー番号およびQRコードを発行します。

---

## 対応サービス

| サービス名 | 対象コンビニ | 発行内容 |
|---|---|---|
| **ネットワークプリント (networkprint.ne.jp)** | ファミリーマート、ローソン、ポプラ、ミニストップ | 10桁ユーザー番号 / 有効期限 / QRコード |
| **かんたんnetprint (printing.ne.jp)** | セブン-イレブン | 8桁プリント予約番号 / 有効期限 / QRコード |

---

## セットアップ

### 依存パッケージのインストール
`uv` を用いて環境構築を行います。

```bash
uv sync --dev
uv run playwright install chromium
```

### 環境変数一覧（[`.env.example`](.env.example) 参照）

| 環境変数 | 用途 |
|---|---|
| `NETWORKPRINT_USER` / `NETWORKPRINT_PASSWORD` | ネットワークプリント（ファミマ/ローソン等）会員認証情報 |
| `SEVEN_USER` / `SEVEN_PASSWORD` | セブン-イレブン ネットプリント会員認証情報 |
| `NETPRINT_ALLOWED_DIRS` | アップロードを許可するディレクトリ（OSの区切り文字で複数指定可） |
| `NETPRINT_CHROMIUM_NO_SANDBOX` | `1` を指定した場合のみ Chromium に `--no-sandbox` を付与（通常は未設定推奨） |
| `NETPRINT_LOG_LEVEL` | ログレベル（`DEBUG` / `INFO` / `WARNING` / `ERROR`、デフォルト: `WARNING`） |

---

## CLIでの使用方法

### 1. 基本コマンド
```bash
# 全コンビニ向けにアップロード (デフォルト: A4)
uv run netprintconnect upload document.pdf

# 複数ファイルを一括アップロード（共有ブラウザ＋並列実行）
uv run netprintconnect upload file1.pdf file2.jpg

# 用紙サイズ指定
uv run netprintconnect upload document.pdf --paper B4
uv run netprintconnect upload photo.jpg --paper "フォト用紙 L"

# 白黒モード・暗証番号（4桁数字）の指定（セブン-イレブン）
uv run netprintconnect upload secret.pdf --target seven --color mono --pin 1234

# 詳細ログ表示
uv run netprintconnect upload document.pdf --verbose
```

### 2. オプション一覧 (`upload`)
- `-t, --target [all|seven|networkprint]`: アップロード先コンビニ（デフォルト: `all`）
- `-p, --paper [A4|B5|B4|A3|L|2L|フォト用紙 L|フォト用紙 2L|はがき]`: 用紙サイズ指定（デフォルト: `A4`）
- `-c, --color [color|mono]`: カラーモード指定（未指定時は店舗選択として概算料金をレンジ表示）
- `--pin [4桁数字]`: 印刷用暗証番号（セブン-イレブンのみ対応。ネットワークプリントでは無視され警告が表示されます）
- `-u, --user [ID/Mail]`: 会員ログイン用ユーザーID/メールアドレス（単一サービス指定時のみ）
- `-P, --password [PASS]`: 会員ログイン用パスワード（環境変数の利用を推奨）
- `--no-qr`: QRコード画像のローカル保存を無効化
- `--json-output`: スクリプト連携用JSON出力（`estimated_cost` を含む）
- `-v, --verbose`: 詳細ログ（DEBUGレベル）を標準エラー出力へ表示

全件アップロード失敗時は終了コード `1` で終了します。

### 3. 会員ログインモード（有効期限の延長・マイボックス登録）
未指定時は登録不要のゲストモードで動作しますが、環境変数を設定すると会員モードでログインしてアップロードできます。

```bash
# ネットワークプリント (ファミマ/ローソン等)
export NETWORKPRINT_USER="user@example.com"
export NETWORKPRINT_PASSWORD="your_password"

# ネットプリント (セブン-イレブン)
export SEVEN_USER="user@example.com"
export SEVEN_PASSWORD="your_password"
```

> **注意（実機検証状況）**: 会員ログイン後の画面DOMは実アカウントでの実機検証を未実施です。
> 必要なリンク・ファイル選択・登録ボタン・完了確認または予約番号/ユーザー番号が取得できない場合は、偽の成功を返さずに `RuntimeError` で安全に失敗します。ローカルHTMLモックによる結合テストで各分岐を検証しています。

### 4. JSON出力モード
`--json-output` オプションを指定すると、標準出力に構造化JSON（`success` / `results`（`estimated_cost` 含む）/ `errors`）のみを出力します。

```bash
uv run netprintconnect upload document.pdf --json-output
```

### 5. 一時ファイルのクリーンアップ
生成されたQRコード画像（`*_qr.png`）および `debug_*.png` を削除します（シンボリックリンクはスキップします）。

```bash
# 対象ファイルを確認するだけ（削除しない）
uv run netprintconnect clean --dry-run

# サブディレクトリを含めて再帰的にクリーンアップ
uv run netprintconnect clean --recursive
```

### 6. MCP サーバーの直接起動
```bash
uv run netprintconnect server
```

---

## MCP (Model Context Protocol) サーバー

Claude Desktop 等のAIエージェントツールとして組み込んで使用できます。

### 設定例 (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "netprintconnect": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/NetPrintConnect",
        "run",
        "netprintconnect",
        "server"
      ],
      "env": {
        "NETPRINT_ALLOWED_DIRS": "/path/to/PrintQueue"
      }
    }
  }
}
```

※以下のコマンドを実行すると、使用中の環境に合わせた設定JSON（`env.NETPRINT_ALLOWED_DIRS` 付き）を出力できます。

```bash
uv run netprintconnect setup-claude
```

### 提供ツール
- `upload_document_for_print(file_path: str, target: str = "all", paper_size: str = "A4", color_mode: str | None = None, pin: str | None = None, save_qr: bool = True)`
  - セキュリティ上の理由から、`user_id` / `password` はツール引数として受け付けず、環境変数（`NETWORKPRINT_USER` / `NETWORKPRINT_PASSWORD`, `SEVEN_USER` / `SEVEN_PASSWORD`）からのみ取得します。
  - 許可ディレクトリを制限するため、`NETPRINT_ALLOWED_DIRS` の設定を推奨します。
  - 戻り値には予約番号・用紙サイズ・カラーモード・ページ数（未取得時は `"未取得"`）・概算料金・有効期限・QRコードパス・PIN 非対応サービスでの注意案内が含まれます。

---

## 開発・テスト

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest -v
```

## ライセンス

[MIT License](LICENSE)
