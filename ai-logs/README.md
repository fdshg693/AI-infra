# AI ログ基盤

- AI コーディングツール等の実行ログを集約する基盤（さくらのクラウド VM 上で稼働中）
- 調査した参考URL・要点は [references.md](references.md) にまとめている

## 背景・目的

- Claude Code / Codex CLI など、複数の AI コーディングツールを日常的に使っており、それぞれが個別にログ・使用状況を溜め込んでいる
- ツールをまたいで「いつ・何を・どれだけ使ったか」を横断的に把握できる場所がなく、振り返りや改善につなげにくい
- 各ツールが標準サポートしている OpenTelemetry (OTel) のテレメトリ送信機能を使って、自前の基盤にログを集約し、Grafana で横断的に見られるようにする

## スコープ

対象（v1）:

- Claude Code
- Codex CLI

対象外（将来検討）:

- GitHub Copilot（CLI / VS Code 拡張）
  - CLI は `COPILOT_OTEL_EXPORTER_TYPE` 等で OTel 送信に対応しているが、VS Code 拡張側は別設定（`github.copilot.chat.otel.*`）が必要で、対応が二系統に分かれる
  - 組織の Audit Log（`copilot.chat_message_sent` 等）は Enterprise/Business プラン前提かつローカルのプロンプト本文までは含まれないため、個人利用の本基盤とは相性が悪い
  - 上記の複雑さから v1 では見送り、需要が出たら別途対応する
- 複数人での共有利用（v1 は自分一人での利用を前提とした設計）

## 要件定義

### 機能要件

- Claude Code / Codex CLI から OTLP でログを受信し、永続化できること
- Grafana から時系列・ツール別・セッション別にログを検索・閲覧できること
- IaC（Terraform）でインフラを再現可能な形で構築・破棄できること

### 非機能要件

- 個人利用規模のログ量を、最安クラスの VM 1 台で運用できること
- クラウドプロバイダ（さくらのクラウド）や自前 VM から他環境への移行が、Docker Compose の構成を持っていけば大きな手戻りなく行えること
- OTLP 受信エンドポイントを外部に公開する場合、認証なしでログを注入されない設計であること

## アーキテクチャ

### データフロー

```text
[Claude Code]  --OTLP/HTTP over TLS, Bearer Token-->            (:4318)
[Codex CLI]    --OTLP/HTTP over TLS, Bearer Token-->  [Caddy] --(compose network, plaintext)--> [OpenTelemetry Collector] --OTLP--> [Loki] <-- [Grafana]
```

- 開発者のローカルマシンから、さくらのクラウド VM 上の Caddy へ `https://<VMのIP>:4318` で送る。Caddy が Let's Encrypt の IP アドレス証明書で TLS を終端し、コンテナ間ネットワークだけで Collector に渡す。認証は Collector の Bearer Token
- Collector はログを Loki のネイティブ OTLP エンドポイントへ転送する
- Grafana は Loki をデータソースとして参照し、閲覧用 UI を提供する（SSH トンネル経由でのみアクセス可能）
- トレース（Claude Code は beta、Codex CLI は正式対応）は v1 スコープ外。Collector を中心に据えた構成にしてあるため、将来追加する場合は Collector から Tempo/Jaeger 等への転送を追加すればよい

### コンポーネント（Docker Compose）

| コンポーネント                                | 役割                                 | 備考                                                                                                                                                      |
| --------------------------------------------- | ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `caddy`（2.11.9）                             | OTLP の TLS 終端                     | Let's Encrypt の IP 証明書（`shortlived`、160 時間）を HTTP-01（80 番）で取得・自動更新。4318 だけを公開し Collector へ転送。証明書は volume `caddy-data` |
| `otel-collector`（`otelcol-contrib` 0.153.0） | OTLP 受信・認証・整形・Loki への転送 | `opentelemetry-collector-contrib` イメージ（Loki 向け OTLP エクスポータ・bearertokenauth extension を使うため contrib 版が必要）                          |
| `loki`（3.5.0）                               | ログの永続化・クエリ                 | 単一バイナリ構成（filesystem ストレージ）。保持は 14 日（Compactor の retention）で、それ以前は Blob アーカイブ側にだけ残る                               |
| `grafana`（12.4.10）                          | 可視化・閲覧 UI                      | データソースは Loki のみ。ホストのループバックにのみポート公開                                                                                            |
| `archive-exporter`                            | Loki → Azure Blob の日次コピー       | Compose 常駐。毎日 01:15 UTC に昨日（UTC）分を gzip JSONL で Cool へ。Loki HTTP はホスト非公開のまま `http://loki:3100` を使う                            |

## ディレクトリ構成

```text
infra/ai-logs/
├── README.md                 # このファイル
├── references.md             # 調査メモ
├── docs/
│   ├── client-setup.md        # クライアント側（Claude Code・VS Code・WSL）のセットアップと動作確認
│   └── telemetry-data.md      # Claude Code から何が送られ、本基盤に何が残るか
├── docker/                   # VM にそのまま配置している構成一式
│   ├── docker-compose.yml
│   ├── Caddyfile              # OTLP の TLS 終端（Let's Encrypt の IP 証明書）
│   ├── otel-collector-config.yaml
│   ├── loki-config.yaml     # Compactor の retention（14日）もここ
│   ├── .env.example           # 実体の .env は VM 上でのみ作成（OTLP_AUTH_TOKEN, GRAFANA_ADMIN_PASSWORD, Azure Blob）
│   ├── grafana/provisioning/datasources/datasources.yaml
│   └── archive-exporter/      # 日次エクスポート・ローカル pull/list の正本（just deploy は docker/ しかコピーしない）
│       ├── archive_logs.py
│       ├── Dockerfile
│       └── requirements.txt
├── terraform/                 # さくらのクラウド VM・ディスクの IaC
│   ├── provider.tf
│   ├── variables.tf
│   ├── main.tf
│   ├── outputs.tf
│   ├── terraform.tfvars.example   # 実際の値は terraform.tfvars（gitignore対象）
│   ├── archive/               # Azure Blob アーカイブ（RG・ストレージアカウント・コンテナ）の IaC。state は VM と別
│   │   ├── provider.tf / variables.tf / main.tf / outputs.tf
│   │   └── terraform.tfvars.example   # subscription_id・storage_account_name（実体は gitignore）
│   └── ingest/                # AWS の受け口（受信 Lambda・S3・予算）の IaC。state は共有 state バケット
├── lambda/
│   ├── handler.py             # 受信 Lambda（OTLP の JSON を確かめて S3 に保存する）
│   └── stopper.py             # 停止用 Lambda（予算を超えたら受信 Lambda を止める）
├── scripts/
│   ├── manage.py              # AWS の受け口の plan・apply・トークン発行・動作確認（justfile の ingest-*）
│   ├── logs.py                # S3 のログの検索・閲覧（justfile の logs-s3・search・pull・list）
│   ├── client_env.py          # Claude Code・Codex CLI の送信設定を端末に入れるスクリプト（justfileから呼ばれる）
│   └── archive_azure.sh       # archive-env の実体（Terraform の output の接続文字列を VM とローカルの .env へ書く。VM にはコピーしない）
├── justfile                   # Terraform・VMセットアップ・デプロイ・動作確認のレシピ集
└── .env.example                # ローカル開発マシン用（SERVER_IP, OTLP_AUTH_TOKEN, Azure Blob）
```

## インフラ構成（さくらのクラウド）

- VM: 石狩第1ゾーン（`is1a`）、1 コア / 2GB プラン + SSD 20GB（月額 440円）で稼働中。OS は AlmaLinux 9
  - 2026-11-18 に 1GB（月額 1,540円）から 2GB に上げた。1GB では swap を常時約 400MB 使い、Loki の内部 gRPC に `DeadlineExceeded` が出ていた。`memory` の変更は in-place（`terraform plan` は 0 add / 1 change / 0 destroy）で、VM は停止・起動されるがディスクとグローバル IP はそのまま。サーバーのリソース ID だけ変わる
  - 2GB では kernel の `crashkernel`（2G〜64G で 256M）が効くため、`free` の total は約 1.7GB になる
  - OS 更新: 2026-11-18 に `dnf upgrade -y`（343 件、kernel 5.14.0-741.22.1）→ 再起動。5 コンテナは `restart: unless-stopped` で自動で戻り、`verify-tls` / `verify-otlp-auth` / `verify-client` も通った。openssh-server の更新で sshd が再起動され、`just ssh` 経由で流した `dnf` の SSH セッションは切れる（トランザクション自体は完了する）ので、長い更新は `nohup` か `tmux` で流す
- Terraform provider は `sacloud/sakura`（v3系、Terraform Plugin Framework採用、Terraform 1.11以降が必要。適用時点の実績は 3.12.5）
  - `sacloud/sakuracloud`（v2系）は 2026-12-31 でメンテナンス終了予定（v2/v3に互換性なし）のため、最初からv3を採用した
  - リソース名は `sakuracloud_*` ではなく `sakura_*`（`sakura_server` / `sakura_disk`）。`network_interface` / `disk_edit_parameter` はオブジェクト構文（`= { ... }` / `= [{ ... }]`）
- `disk_edit_parameter.ssh_keys` にSSH公開鍵（専用鍵 `~/.ssh/ai_logs_ed25519`）を直接注入し、`disable_pw_auth = true` でパスワード認証を無効化した状態で構築している（構築後に手動でSSH鍵に切り替える手順は不要）

### リソース使用量の実測値

Loki + Grafana + OTel Collector を 1コア/1GB の VM で同時稼働させる想定に対して、ローカルDocker検証時点で以下を計測している（Phase 1検証時の記録、2026-07-09）:

- Claude Code のみからイベント送信後: 合計 約145MiB（Grafana 58MiB + otel-collector 35MiB + Loki 52MiB）
- Claude Code + Codex CLI 双方からイベント送信後: 合計 約172MiB（Grafana 65MiB + otel-collector 37MiB + Loki 70MiB）

いずれもアイドル起動直後・少数イベント送信直後の値。

継続稼働の実測（2026-11-18、1GB VM で約 2 か月の連続稼働後）: collector 74MiB / grafana 107MiB / loki 81MiB / archive-exporter 1MiB（合計約 260MiB）、volume `loki-data` 816K（保持 14 日が効いている）、ディスク使用 51%（20GB 中 9.4GB）、swap は常時約 400MB 使用。2GB に上げて Caddy を足した直後は caddy 17MiB、swap 0。

## セキュリティ・アクセス制御

- 利用者は自分一人のみを想定
- Grafana: `docker-compose.yml` でポートを `127.0.0.1:3000:3000` にバインドし外部非公開。閲覧するときは `just tunnel` でSSHトンネルを張ってアクセスする
- OTLP 受信エンドポイントは TLS（Caddy）+ `bearertokenauth`。外に出すポートは compose の `ports` で決まり、`80`（ACME の HTTP-01。証明書の取得・更新に要る）と `4318`（OTLP/HTTP over TLS）だけ。Collector の 4317/4318 はホストに公開せず、平文の OTLP は外から届かない。トークンなしのリクエストは 401（`just verify-otlp-auth`）、証明書と平文の拒否は `just verify-tls` で確認できる
- 証明書は Let's Encrypt の IP アドレス証明書（`shortlived` プロファイル、有効 160 時間）。公的 CA なのでクライアント側に CA の設定は要らない（Windows・WSL の Claude Code で確認済み）。Caddy が期限前に自動更新し、VM が長く止まっていても起動時に取り直す。80 番を閉じると更新できなくなる
- gRPC（4317）は公開していない。Claude Code の gRPC エクスポータ（grpc-js）は接続先の IP をそのまま TLS の servername に渡し、Node が `ERR_INVALID_ARG_VALUE` で拒否するため、IP 証明書では使えない。Claude Code は OTLP/HTTP（`http/protobuf`）で送る

## AWS の受け口（VM の後継）

VM を置き換える受け口。`just env-install`・`just codex-install` はここを送信先に書く。VM は、まだ切り替えていない端末のために動かしている。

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
just logs-s3 15m 200 claude-code                                    # 直近のログ（端末の時刻で表示）
just search --jst --date 2026-12-19 --grep 'api_request|tool_result'
just search --from 2026-12-01 --json --label event_name=api_request | jq -r .labels.model
just pull --from 2026-12-01                                         # temp/logs/jsonl/<UTC 日付>.jsonl に書く
just list                                                           # 日付ごとのサイズとリクエスト数
```

- 範囲と絞り込みの引数は [`archive-search`](#アーカイブの検索ダウンロード) と同じ。違いは、本文が空のイベント（Codex のほとんど）ではイベント名を表示し、`--grep` もイベント名を見ること。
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

- 送信先は [AWS の受け口](#aws-の受け口vm-の後継)、プロトコルは OTLP/HTTP の JSON（`http/json`）
- 変数は `infra/ai-logs/.env`（`INGEST_ENDPOINT` / `INGEST_TOKEN`）から [`scripts/client_env.py`](scripts/client_env.py) が作り、`just env-install` で `~/.claude/settings.json` の `env` に入れる（Windows では WSL の中にも入れる）。`settings.json` を同期している端末では、Claude Code の管理者設定に入れる（`just env-install managed`）。CLI と VS Code 拡張で共有され、起動のされ方に関係なく効くため、Windows のユーザー環境変数や `claudeCode.environmentVariables` は使わない
- 手順・VS Code と WSL の確認・動作確認・トラブルシュートは [docs/client-setup.md](docs/client-setup.md)
- 何が送られ、Loki に何が残るか（イベント・属性・本文の伏せられ方・LogQL の例）は [docs/telemetry-data.md](docs/telemetry-data.md)。Loki でインデックス化されるラベルは `service_name`（`claude-code`）だけで、ほかの属性は structured metadata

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
- 0.143.0時点でOTLPメトリクスのエクスポート自体は成功する（`HttpMetricsClient.ExportSucceeded`）が、本基盤のCollector設定は `logs` パイプラインのみのため、メトリクスは受信されても破棄される
- Loki に取り込まれた際の `service_name` ラベル値は `codex_exec`（`codex exec` サブコマンドで検証したため。対話モードでの値は未検証）

## 運用

### justfile レシピ一覧

`cd infra/ai-logs` してから実行する（`just -f infra/ai-logs/justfile <recipe>` でリポジトリルートから直接呼ぶことも可能）。

| レシピ                                             | 内容                                                                                                                                                                                                                                                                 |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `just tf-init`                                     | `terraform init`                                                                                                                                                                                                                                                     |
| `just tf-plan`                                     | `terraform plan`                                                                                                                                                                                                                                                     |
| `just tf-apply`                                    | `terraform apply`                                                                                                                                                                                                                                                    |
| `just tf-destroy`                                  | `terraform destroy`                                                                                                                                                                                                                                                  |
| `just ip`                                          | VMのグローバルIPを表示                                                                                                                                                                                                                                               |
| `just ssh`                                         | VMにSSH接続                                                                                                                                                                                                                                                          |
| `just provision`                                   | VM上にDocker / Docker Composeをインストール（初回のみ、冪等）                                                                                                                                                                                                        |
| `just vm-env`                                      | VM上に `/opt/ai-logs/.env` を生成（既存があれば何もしない）                                                                                                                                                                                                          |
| `just deploy`                                      | `docker/` をVMへ転送し `docker compose up -d --build`（ローカル `docker/.env` は載せない。VM の `.env` は上書きせず、`SERVER_IP=<VMのIP>` の行だけ書き直す。`loki-config.yaml` / `Caddyfile` だけを変えたときは別途 `docker compose restart loki` / `caddy` が必要） |
| `just archive-tf-init`                             | `terraform/archive/` で `terraform init`（Azure のアーカイブ用。VM の `terraform/` とは state が別）                                                                                                                                                                 |
| `just archive-tf-plan`                             | `terraform/archive/` で `terraform plan`。apply は「0 to destroy」のときだけ                                                                                                                                                                                         |
| `just archive-tf-apply`                            | `terraform/archive/` で `terraform apply`（RG + LRS Cool ストレージアカウント + コンテナ。skills-site の SWA 用 RG とは別）                                                                                                                                          |
| `just archive-env`                                 | Terraform の output の Blob 接続文字列を、既存の VM `/opt/ai-logs/.env` とローカル `.env` へ追記（`vm-env` は既存ファイルを触らない）                                                                                                                                |
| `just archive-export <date>`                       | VM 上で 1 UTC 日分をワンショット export（`docker compose run --rm`）                                                                                                                                                                                                 |
| `just archive-backfill [... ]`                     | VM 上で既存 Loki ログを日付単位でバックフィル（直列。`--from` / `--to` を渡せる）                                                                                                                                                                                    |
| `just archive-list [--from D] [--to D]`            | ローカルから Blob の日付・`_status` マーカー・サイズを一覧                                                                                                                                                                                                           |
| `just archive-pull <date>\|--from D --to D\|--all` | ローカルの `temp/ai-logs-archive/` へ UTC 日付を落として `.jsonl` に展開（gz は ETag でキャッシュ。gitignore 済み。リポジトリにログ本文を入れない）                                                                                                                  |
| `just archive-search [...]`                        | アーカイブをローカルのキャッシュ経由で検索（`--service`・`--label k=v`・`--grep`・`--since`/`--until`・`--jst`・`--json`。下記「アーカイブの使い方」）                                                                                                               |
| `just show-secrets`                                | VM上の `/opt/ai-logs/.env` の中身を表示                                                                                                                                                                                                                              |
| `just tunnel [local] [remote]`                     | SSHトンネル（既定は Grafana の `localhost:3000`）。例: `just tunnel 3001`（ローカルだけ変更）                                                                                                                                                                        |
| `just stats`                                       | VM上の `docker stats --no-stream`                                                                                                                                                                                                                                    |
| `just verify-otlp-auth`                            | OTLPエンドポイント（`https://<IP>:4318`）のトークン必須化を確認（401期待。証明書の検証込み）                                                                                                                                                                         |
| `just verify-tls`                                  | 4318 の証明書（発行者・期限・SAN の IP）を表示し、4317 が閉じていること・平文 HTTP が Collector に届かない（Caddy の 400）ことを確認                                                                                                                                 |
| `just verify-pipeline`                             | 合成ログを `https://<IP>:4318/v1/logs` に送り Loki まで届くかを確認（AI CLI を使わない）                                                                                                                                                                             |
| `just verify-client`                               | 実際の `claude -p` を一時 `--settings` ファイル付きで実行し、そのセッションのログが S3 に届いたかを確認                                                                                                                                                              |
| `just verify-grafana-private`                      | Grafanaが外部非公開であることを確認                                                                                                                                                                                                                                  |
| `just env-emit [bash\|pwsh]`                       | Claude Code用OTLP環境変数をCURRENTシェル向けに出力（一時追加、evalして使う）                                                                                                                                                                                         |
| `just env-install [target] [distro]`               | 上記を `~/.claude/settings.json` の `env` にマージ（永続追加）。既定は Windows なら Windows と WSL、ほかは実行した OS。`managed` で Claude Code の管理者設定に入れる                                                                                                 |
| `just env-purge [target] [distro]`                 | 上記のキーを削除（target は `env-install` と同じ。旧方式の Windows ユーザー環境変数も消す）                                                                                                                                                                          |
| `just codex-install` / `just codex-purge`          | 実行した OS の `~/.codex/config.toml` に `[otel]` を足す / 消す                                                                                                                                                                                                      |
| `just test`                                        | ユニットテスト（一時的なホームと偽の AWS を使い、送信しない）                                                                                                                                                                                                        |

### 初期構築・再デプロイの流れ

1. さくらのクラウド コントロールパネルでAPIキー（アクセスレベル「作成・削除」）を発行
2. `terraform/terraform.tfvars.example` を `terraform.tfvars` にコピーし、`sakura_token` / `sakura_secret` / `ssh_public_key`（`~/.ssh/ai_logs_ed25519.pub` の中身）を埋める
3. `just tf-init` → `just tf-plan` → `just tf-apply` → `just ip` でVMを構築
4. `just ssh` で疎通確認（別ターミナルでパスワード認証が拒否されることも確認）
5. `just provision` でDocker導入 → `just vm-env` で `.env`（`OTLP_AUTH_TOKEN` / `GRAFANA_ADMIN_PASSWORD`）を生成 → `just deploy` で `docker/` を配置・起動
6. `just verify-tls` / `just verify-otlp-auth` / `just verify-grafana-private` / `just stats` で動作確認（初回の証明書取得は数秒。試行を繰り返すときは VM の `.env` に `ACME_CA=https://acme-staging-v02.api.letsencrypt.org/directory` を入れて staging で試し、通ったら消して `docker compose up -d caddy`。volume `caddy-data` は消さない）
7. `just tunnel` を張った状態で `just show-secrets` を確認しつつ <http://localhost:3000> にログイン
8. ローカル開発マシン側: [docs/client-setup.md](docs/client-setup.md) の手順で `.env` を用意して `just env-install`（Claude Code。送信先は AWS の受け口）と `just codex-install`（Codex CLI）
9. アーカイブ: `terraform/archive/terraform.tfvars` を作る → `just archive-tf-init` → `just archive-tf-apply` → `just archive-env` → `just deploy` → `just archive-backfill` → `just archive-list`（詳細は上記「アーカイブの使い方」）

`docker/` の内容を更新した場合は `just deploy` を再実行するだけでよい（ローカルの `docker/.env` は転送せず、VM 上の `/opt/ai-logs/.env` は上書きしない）。ただし `loki-config.yaml` / `Caddyfile` のような bind mount された設定ファイルだけの変更では Compose がコンテナを再作成しないため、`docker compose restart loki`（または `caddy`）を別途実行する。`archive-exporter` は Dockerfile があるので、スクリプトや依存を変えたあとの `deploy` はイメージをビルドし直す。

### ログの保持期間（ホット 14 日 / コールド Blob）

Loki の保持は `docker/loki-config.yaml` の `compactor` + `limits_config` で行う。

| 設定                                      | 値                | 意味                                                                        |
| ----------------------------------------- | ----------------- | --------------------------------------------------------------------------- |
| `compactor.retention_enabled`             | `true`            | これが `false` だと Compactor は compact のみで、ログは無期限に残る         |
| `compactor.delete_request_store`          | `filesystem`      | `object_store: filesystem` のときの必須値（`shared_store` は 3.5 系に無い） |
| `compactor.working_directory`             | `/loki/compactor` | volume `loki-data` の中。marker をコンテナ再作成で失わない                  |
| `compactor.retention_delete_delay`        | `2h`              | 誤設定の取り消し窓。削除は判定から 2 時間遅れて走る                         |
| `compactor.retention_delete_worker_count` | `4`               | 公式サンプルの 150 は 1コア/1GB の VM には過大                              |
| `limits_config.retention_period`          | `336h`（14 日）   | ホットで保持する期間                                                        |
| `limits_config.max_query_lookback`        | `336h`            | 14 日より前はクエリ自体を返さない（保持外を Grafana から引かせない）        |

注意点:

- **`reject_old_samples_max_age: 168h` は保持期間ではない。** 「168 時間より古いサンプルの新規取り込みを拒否する」設定であり、保存済みログを消さない。両者を混同しない
- **バックフィルが済んでいない状態で `retention_period` を入れない。** まだ Blob に無い過去ログが消える。`just archive-list` で日付と `_status` マーカーが揃っていることを先に確認する
- **`just deploy`（`docker compose up -d`）だけでは Loki は設定を読み直さない。** `loki-config.yaml` は bind mount なのでコンテナ定義が変わらず、Compose が再作成しない。設定を変えたら `just ssh` して `cd /opt/ai-logs && docker compose restart loki`
- 保持の変更は**遡及しない**（[公式](https://grafana.com/docs/loki/latest/operations/storage/retention/)）。有効化前に取り込み済みの 14 日超チャンクは自然には消えないことがある。バックフィル済みであることを確認したうえで、**一度きり**の掃除として次のどちらかを行う
  1. 推奨: Compactor の削除 API（`POST /loki/api/v1/delete`。`retention_enabled` と `delete_request_store` が前提）
  2. 最終手段: volume `loki-data` の作り直し。**未バックフィルの状態では絶対にしない**
- ディスクの減りはすぐには見えない（`compaction_interval` 10 分 + `retention_delete_delay` 2 時間のあとに sweeper が走る）。`just stats` と VM 上の `docker system df` で後追い確認する

有効化の確認（2026-09-17 実施）: 13 日前の窓は `query_range` でログが返り、14 日以上前の窓は 0 件。`just logs` の直近閲覧は従来どおり。

### アーカイブの使い方（Azure Blob）

直近のログは今までどおり Grafana / `just logs` で見る。それより古い分は日付単位の gzip JSONL として Azure Blob（GPv2 / LRS / Cool）へコピーし、必要になったときだけローカルへ落とす。

日付のキーは **UTC**（blob 名 `yyyy/mm/dd.jsonl.gz`）。JST の「昨日」とは 9 時間ずれる。日次ジョブは常駐コンテナが毎日 **01:15 UTC** に昨日（UTC）分を export する（`just deploy` で載る。ホスト cron は使わない）。同じ日の成功後は `_status/yyyy/mm/dd.ok` を置き、マーカーがある日はスキップする（Cool の上書き課金を避ける。やり直すときは `export --force`）。

セットアップ:

1. `az login` 済みであること（skills-site と同じサブスクリプションでよいが、**SWA 用 RG `rg-ai-skill-catalog` には足さない**）
2. `terraform/archive/terraform.tfvars.example` を `terraform.tfvars` にコピーし、`subscription_id`・`storage_account_name` を埋める
3. `just archive-tf-init` → `just archive-tf-plan` → `just archive-tf-apply` — RG `rg-ai-logs-archive` + ストレージアカウント + コンテナ `ai-logs`
4. `just archive-env` — Terraform の output の接続文字列を VM の `/opt/ai-logs/.env` とローカル `.env` へ追記（`just vm-env` は既存 `.env` を触らない）
5. `just deploy` — `archive-exporter` イメージを VM でビルドして常駐 `serve` を起動
6. `just archive-backfill` — 既存 Loki ログを一度バックフィル（1GB VM 向けに直列。未完了なら保持期間の変更はしない）
7. `just archive-list` で日付とマーカーの差を確認。見るときは下記「アーカイブの検索・ダウンロード」
8. ここまで揃ってから Loki の保持期間を入れる（上記「ログの保持期間」）

Azure 側のリソースは `terraform/archive/` が正本。`az` やポータルで直接変えない（次の plan で差分になる）。もとは `az` CLI（旧 `just archive-provision`）で作り、2026-11-18 に `import` ブロックで取り込んだ（plan は 3 import / 2 in-place（tag `managedBy` と `public_network_access`）/ 0 destroy、Blob はそのまま）。ストレージアカウントとコンテナは `prevent_destroy`。`terraform.tfstate` はアカウントキーを平文で含む（gitignore 済み。コミットしない）。

資格情報が無いときは `serve` は exit せずエラーを出して次の 01:15 UTC まで待つ（`restart: unless-stopped` の再起動ループを避ける）。ローカルの `archive-list` / `archive-pull` は `uv run --with-requirements docker/archive-exporter/requirements.txt` 経由で、`azure-storage-blob` を uv がその場で用意する（`.venv` への事前インストールは不要）。

#### アーカイブの検索・ダウンロード

```sh
just archive-search --jst --date 2026-11-17                         # JST の 11/17（UTC の 2 日分を読んで時刻で絞る）
just archive-search --from 2026-11-01 --grep 'api_request|tool_result' --label terminal_type=vscode
just archive-search --all --json --label event_name=api_request | jq -r .labels.model
just archive-pull --from 2026-11-01 --to 2026-11-07                 # .jsonl を temp/ai-logs-archive/ に作る
just archive-pull --all                                             # 全日付を手元へ（バックアップ用）
```

- 範囲は `--date`・`--from`/`--to`（片方だけなら端はアーカイブの最初／最後の日付）・`--all` のどれか。`search` は `--since`/`--until`（ISO 日時。タイムゾーン無しは UTC、`--jst` なら JST）だけでもよい。`--grep` は本文（`line`）への正規表現、`--label` は完全一致で繰り返せる
- 読むのは `_status/*.ok` がある日付だけ（無い日付は警告して飛ばす）。ダウンロード前に日数と合計サイズを表示する
- キャッシュは `temp/ai-logs-archive/` の `yyyy-mm-dd.jsonl.gz` と `.etag`。Blob の ETag が変わった（`export --force` で上書きされた）日付だけ落とし直す。`search` は gz のまま読み、`.jsonl` は `pull` したときだけ作る

## 既知の注意点・ハマりどころ

- `just env-install` で書いた `~/.claude/settings.json` の `env` は、Claude Code のセッション開始時に読まれる。**実行中のセッション**（開きっぱなしの VS Code の Claude Code、実行中の `claude`）には反映されないので、セッションを開き直す
- Claude Codeの `OTEL_*` 環境変数は、Bashツール・hook・MCPサーバーなど子プロセスには伝播しない（CLI本体のイベントのみ計装対象）
- Codex CLIの `endpoint` は信号別パス（`/v1/logs`）まで明示しないと404になる（上記「Codex CLI」参照）
- 1コア/1GBプランでは `dnf install` の依存解決だけでOOM Killed（exit 137）になることがあるため、`just provision` は先にswapfile（1GB）を作成してから `dnf` を実行する
- Claude Code の OTLP は gRPC だと IP 証明書の TLS で失敗する（`14 UNAVAILABLE ... ERR_INVALID_ARG_VALUE: The property 'options.servername' ...`）。今の受け口には `http/json` で送る
- Caddy の `default_sni` は外せない。IP 宛ての接続は SNI を送らず、コンテナ内のローカルアドレスは compose ネットワークの IP なので、無いと証明書が見つからず TLS ハンドシェイクが失敗する
- `~/.claude/settings.json` の `env` はプロセスの環境変数より優先される。単発で別の送信先を試すときは、環境変数ではなく `claude --settings <一時ファイル>` で渡す（`verify_client.sh` がそうしている）
- PowerShell で `[Environment]::SetEnvironmentVariable(name, $null, "User")` を呼ぶと `$null` が空文字になり、変数は消えずに空値で残る。消すときは `[NullString]::Value` を渡す（`client_env.py` の旧方式ユーザー環境変数の削除）
- OTLPログの属性からLokiラベルへの変換規則はLoki/Collectorのバージョンに依存する。実データで確認したラベルは [docs/telemetry-data.md](docs/telemetry-data.md#loki-での見え方) の通り（`service_name` のみインデックス化）
- `loki-config.yaml` / `Caddyfile` は bind mount なので、それだけを変えたときは `just deploy` だけでは反映されない（`docker compose restart loki` / `caddy` が必要）
- Loki の `reject_old_samples_max_age` は取り込み拒否であり保持期間ではない。保持は Compactor の `retention_enabled` + `retention_period`
- Grafana 12.4.10 では Explore の Loki Label ドロップダウンが選択中の時間範囲に追従する（10.2.3 では範囲を変えても Label が空のまま残ることがあった）

## オープン課題・今後の TODO

- [x] ~~OTLPトークンがTLSなし平文HTTPを流れる~~: 2026-11-18 に Caddy + Let's Encrypt の IP 証明書で TLS 化した（上記「セキュリティ・アクセス制御」）
- [x] ~~メモリプラン変更時の挙動が未検証~~: 2026-11-18 に `memory = 2` へ変更。in-place（ディスク・IP は維持、サーバー ID だけ変わる）だった（上記「インフラ構成」）
- [ ] **継続稼働時のリソース使用量**: 2026-11-18 に約 2 か月分を実測した（上記「リソース使用量の実測値」。ディスクは 14 日分で `loki-data` 816K）。2GB + Caddy の構成での長期の推移は `just stats` で引き続き見る
- [x] ~~保持有効化前に取り込んだ 14 日超チャンクの一度きりの掃除~~: 2026-11-18 に確認し、`/loki/chunks` に 15 日超のチャンクは残っていなかったので対処不要
- [ ] （任意・将来検討）さくらのクラウドのパケットフィルタ（`sakura_packet_filter` / `sakura_packet_filter_rules`）によるソースIP制限は追加の防御層として有効だが、自宅IPが動的な場合は効果が限定的なため未導入。入れる場合も 80 番（ACME の HTTP-01）は Let's Encrypt の検証元が不定なので全開放のままにする
- [ ] GitHub Copilot対応要否を再検討する
