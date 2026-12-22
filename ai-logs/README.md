# AI ログ基盤

Claude Code と Codex CLI の実行ログを、各ツールの OpenTelemetry（OTel）送信機能で 1 か所に集める基盤。「いつ・何を・どれだけ使ったか」を、ツールと端末をまたいで調べられる。AWS の Lambda が受けて S3 に保存し、読むときは手元のコマンドで検索する。常時稼働のサーバーは無い。

届くのは利用イベント（ツール名・トークン数・費用など）で、会話の本文は含まない。会話の全文を残すのは [agent-log-archive](../agent-log-archive/README.md)。

調査した参考 URL は [references.md](references.md)。

## スコープ

対象は Claude Code と Codex CLI のログ。自分一人で使う前提で設計している。

対象外:

- **メトリクスとトレース** — トークン数と費用は、ログの `api_request` イベントから集計できる。
- **GitHub Copilot** — CLI と VS Code 拡張で OTel の設定が分かれる。組織の Audit Log は Enterprise/Business プランが前提で、手元のプロンプトを含まない。必要になったら検討する。
- **複数人での共有**

## ディレクトリ構成

```text
infra/ai-logs/
├── docs/
│   ├── client-setup.md     # 端末側のセットアップと動作確認
│   └── telemetry-data.md   # 何が送られ、何が残るか
├── lambda/
│   ├── handler.py          # 受信 Lambda（OTLP の JSON を確かめて S3 に保存する）
│   └── stopper.py          # 停止用 Lambda（予算を超えたら受信 Lambda を止める）
├── terraform/ingest/       # 受信 Lambda・S3・予算。state は共有 state バケット
├── scripts/
│   ├── manage.py           # 受け口の plan・apply・トークン発行・動作確認（ingest-*・verify-ingest）
│   ├── logs.py             # S3 のログの検索・閲覧（logs・search・pull・list）
│   ├── client_env.py       # 送信設定を端末に入れる（env-*・codex-*）
│   └── verify_client.sh    # 実際の claude のログが S3 に届くかを確かめる（verify-client）
├── tests/
├── justfile
└── .env.example            # 送信先とトークン
```

## 受け口（AWS）

```text
OTLP/HTTP（JSON）+ Bearer ─▶ Lambda Function URL ─▶ 受信 Lambda ─▶ S3  otlp/yyyy/mm/dd/<本文の sha256>.json.gz
                                                      ▲ 予約同時実行を 0 にする
      AWS Budgets（月 1 USD の実績超過）─▶ SNS ─▶ 停止用 Lambda
```

受け付けるのは、圧縮していない `application/json` の `POST /v1/logs`（2 MB まで）だけ。本文は加工せずに保存し、同じ本文の再送は増えない。応答は [`lambda/handler.py`](lambda/handler.py) の冒頭にまとめてある。

### 作成・変更

AWS の認証情報が要る。タグと state は共通規約に従う（[infra/AGENTS.md](../AGENTS.md#aws-の共通規約)）。

```sh
cp terraform/ingest/terraform.tfvars.example terraform/ingest/terraform.tfvars  # budget_email を埋める
just ingest-token    # 最初の 1 回と、トークンを替えるとき
just ingest-plan     # 差分を表示し、temp/ingest.tfplan に保存する
just ingest-apply    # 保存した plan だけを適用し、URL を .env の INGEST_ENDPOINT に書く
just verify-ingest   # 合成データを送り、200・401・404 と S3 のオブジェクトを確かめる
```

- 別の端末で変えるときは、先に `terraform.tfvars` を写す。`token_sha256s` が欠けたまま apply すると、そのトークンの端末がすべて 401 になる。
- `ingest-token` は今のトークンを残して足すので、新旧の両方が通る。全端末を替えたら、`terraform.tfvars` から古い行を消して apply する。
- 受信 Lambda・Function URL・バケットには `prevent_destroy` を付けてある。作り直すと URL が変わり、全端末の設定がやり直しになる。

### ログを読む

AWS の認証情報が要る。バケット名は Terraform の output から取り、初期化していない端末では `.env` の `LOGS_BUCKET` を使う。

```sh
just logs 15m 200 claude-code                                       # 直近のログ（端末の時刻で表示）
just search --jst --date 2026-12-19 --grep 'api_request|tool_result'
just search --from 2026-12-01 --json --label event_name=api_request | jq -r .labels.model
just pull --from 2026-12-01                                         # temp/logs/jsonl/<UTC 日付>.jsonl に書く
just list                                                           # 日付ごとのサイズとリクエスト数
```

- 範囲は `--date`・`--from`/`--to`（片方だけでもよい）・`--all` のどれか。`search` は `--since`/`--until`（ISO 日時）だけでもよい。日付と時刻は UTC で、`search` に `--jst` を付けると JST になる。
- `--label` は完全一致で、繰り返せる。`--grep` は本文への正規表現。本文が空のイベント（Codex のほとんど）ではイベント名を表示し、`--grep` もイベント名を見る。
- 2026-12-21（UTC）までのログは、以前の基盤（VM 上の Loki）から写した `archive/yyyy/mm/dd.jsonl.gz` にある。どのコマンドも `otlp/` と区別せずに読む。元のデータは消したので、`archive/` が唯一の写し。
- `otlp/` の日付は受信日なので、前後 1 日分も読んでイベントの時刻で絞る。受信日と 2 日以上ずれたイベントは表示されず、警告が出る。
- 読めない部分は飛ばし、件数を最後に警告する。
- ダウンロードしたものは `temp/logs/` に残り、2 回目からは新しい分だけを取る。

集計は、`just pull` した JSONL を [DuckDB](https://duckdb.org/) で読む。例はモデル別の費用:

```sql
SELECT labels->>'model' AS model, count(*) AS requests, round(sum((labels->>'cost_usd')::DOUBLE), 2) AS usd
FROM read_json('temp/logs/jsonl/*.jsonl', columns={ts: 'TIMESTAMPTZ', labels: 'JSON', line: 'VARCHAR'})
WHERE labels->>'event_name' = 'api_request'
GROUP BY ALL ORDER BY usd DESC;
```

### 費用と悪用への備え

常時稼働のリソースは無く、通常の利用（月約 1.4 万リクエスト）なら月約 0.07 USD。

- **同時実行は 5（最大 50 リクエスト/秒）** — 超えた分は 429 になる。Claude Code は再送するが、Codex は再送しないので、その分のログは失われる。
- **月の実績が 1 USD を超えると自動で止まる** — 予算の反映は 1 日最大 3 回なので、止まるまで 1 日程度かかりうる。止まっている間のログは失われる。
- **再開は `just ingest-plan` → `just ingest-apply`** — 通知は月 1 回だけなので、月の途中で再開すると、その月はもう自動では止まらない。
- **トークンが漏れたら**、`terraform.tfvars` からその sha256 を消して apply し、`otlp/` の不審なオブジェクトを消す。止まるまでの最悪値は 1 日約 20 USD・約 8.6 TB の書き込み。トークンで読み出しと削除はできない。

## 端末側の設定

**端末ごとに要る。** Claude Code を使うすべての端末と、Codex CLI を使う端末で行う。無いとエラーも出ずに、その端末のログだけが届かない。要るのは `.env` の 2 つの値（`INGEST_ENDPOINT`・`INGEST_TOKEN`）だけで、Terraform の状態や AWS の認証情報は要らない。

手順は [docs/client-setup.md](docs/client-setup.md)。設定の中身は次節。

## 収集対象ツールのクライアント設定

### Claude Code

- 送信先は [受け口](#受け口aws)、プロトコルは OTLP/HTTP の JSON（`http/json`）
- 変数は `infra/ai-logs/.env`（`INGEST_ENDPOINT` / `INGEST_TOKEN`）から [`scripts/client_env.py`](scripts/client_env.py) が作り、`just env-install` で `~/.claude/settings.json` の `env` に入れる（Windows では WSL の中にも入れる）。`settings.json` を同期している端末では、Claude Code の管理者設定に入れる（`just env-install managed`）。CLI と VS Code 拡張で共有され、起動のされ方に関係なく効くため、Windows のユーザー環境変数や `claudeCode.environmentVariables` は使わない
- 手順・VS Code と WSL の確認・動作確認・トラブルシュートは [docs/client-setup.md](docs/client-setup.md)
- 何が送られ、何が残るか（イベント・属性・本文の伏せられ方・集計の例）は [docs/telemetry-data.md](docs/telemetry-data.md)

### Codex CLI

- `just codex-install` が、次の `[otel]` を `~/.codex/config.toml` に足す（環境変数ではなく設定ファイル方式）。手順は [docs/client-setup.md](docs/client-setup.md#3-codex-cli-に入れるjust-codex-install)

```toml
[otel]
environment = "production"
log_user_prompt = false

[otel.tool_result]
max_bytes = 0

[otel.exporter.otlp-http]
endpoint = "<INGEST_ENDPOINTの値>/v1/logs"
protocol = "json"
headers = { "Authorization" = "Bearer <INGEST_TOKENの値>" }
```

- **`endpoint` には信号別のパス（ログなら `/v1/logs`）まで明示すること**。Codex CLI 0.143.0で検証したところ、ベースURLのみだとログエクスポーターがパスを自動付与せず、404になり送信に失敗した
- `max_bytes = 0` は、コマンドの出力を送らないための設定。引数は残る（[docs/telemetry-data.md](docs/telemetry-data.md#codex-の場合)）
- この設定で、codex-cli 0.179.0 のログが S3 に届き、出力の本文が載らないことを確かめた（2026-12-20、macOS）
- `otel.exporter.<id>.headers`（`map<string,string>`）でカスタムヘッダーを指定できる。キー名は任意なので `Authorization` に `Bearer <token>` を指定すればBearer Token認証に対応できる
- 0.143.0時点でOTLPメトリクスのエクスポート自体は成功する（`HttpMetricsClient.ExportSucceeded`）が、本基盤の受け口は `/v1/logs` だけを受けるので、メトリクスは保存されない
- `service_name` は、`codex exec` では `codex_exec`。対話セッションでは別の値になる

## レシピ一覧

`infra/ai-logs` で実行する。リポジトリルートからは `just -f infra/ai-logs/justfile <レシピ>`。

| レシピ                                    | 内容                                                                  |
| ----------------------------------------- | --------------------------------------------------------------------- |
| `just ingest-token`                       | トークンを作り、`.env` に平文、`terraform.tfvars` に sha256 を書く    |
| `just ingest-init`                        | Terraform を共有 state バケットにつなぐ                               |
| `just ingest-plan` / `just ingest-apply`  | 差分を保存する / 保存した差分を適用する（削除を含むものは適用しない） |
| `just verify-ingest`                      | 合成ログで受け口を確かめる                                            |
| `just logs [期間] [件数] [service]`       | 直近のログを表示する                                                  |
| `just search [...]`                       | 期間・ラベル・正規表現で検索する                                      |
| `just pull [...]`                         | UTC の日付ごとの JSONL を `temp/logs/jsonl/` に書く                   |
| `just list [...]`                         | 日付ごとのサイズとリクエスト数を表示する                              |
| `just env-install [target] [distro]`      | Claude Code の送信設定を入れる。`managed` なら管理者設定に入れる      |
| `just env-purge [target] [distro]`        | その設定を消す                                                        |
| `just env-emit [bash\|pwsh]`              | 今のシェルだけで使う環境変数を出力する                                |
| `just codex-install` / `just codex-purge` | 実行した OS の `~/.codex/config.toml` に `[otel]` を足す / 消す       |
| `just verify-client`                      | 実際の `claude -p` のログが S3 に届くかを確かめる                     |
| `just test`                               | ユニットテスト（一時的なホームと偽の AWS を使い、送信しない）         |

## 既知の注意点

- 送信設定はセッション開始時に読まれる。入れた後は、開いている Claude Code と Codex を開き直す。Codex は常駐のデーモンの再起動も要ることがある（[docs/client-setup.md](docs/client-setup.md#3-codex-cli-に入れるjust-codex-install)）。
- Claude Code の `OTEL_*` は、Bash ツール・hook・MCP サーバーなどの子プロセスに伝わらない。記録されるのは CLI 本体のイベントだけ。
- `~/.claude/settings.json` の `env` は、プロセスの環境変数より優先される。単発で別の送信先を試すときは `claude --settings <一時ファイル>` で渡す（`verify_client.sh` がそうしている）。
- PowerShell の `[Environment]::SetEnvironmentVariable(name, $null, "User")` は、変数を消さずに空の値で残す。消すときは `[NullString]::Value` を渡す（`client_env.py` が、旧方式のユーザー環境変数を消すときに使う）。
- `.gitignore` には、廃止した VM と Azure アーカイブの Terraform の行を残してある。それらを管理していた端末に、鍵を含む state が残っていることがあるため。
