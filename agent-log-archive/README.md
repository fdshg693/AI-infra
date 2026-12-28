# agent-log-archive

AI コーディングツールの会話ログ（全文）の保管先になる、非公開の Azure Blob コンテナを作り、接続情報を渡す基盤。送る・取る・検索するのは [`agent-logs`](../../agent-compat/logs/agent-logs/README.md) CLI で、オブジェクトの名前と中身の形式も `agent-logs` が決める。

利用イベント（ツール名・トークン数・費用など）を集める [ai-logs](../ai-logs/README.md)（AWS）とは別の基盤で、リソースを共有しない。

## 渡すもの

| 渡すもの   | 内容                                                                          |
| ---------- | ----------------------------------------------------------------------------- |
| コンテナ   | Azure Blob Storage の非公開のコンテナ 1 つ（Hot / LRS）。全端末で共有         |
| 接続文字列 | ストレージアカウントのキーを含む。`.env` の `AZURE_STORAGE_CONNECTION_STRING` |
| コンテナ名 | 既定は `sessions`。`.env` の `AZURE_STORAGE_CONTAINER`                        |

使う側に要る操作は、オブジェクトの一覧・読み取り・書き込み・削除の 4 つ。

**全端末が同じ接続文字列を使う。** どの端末からも、ほかの端末の分を読み、消せる。接続文字列が 1 台から漏れると、全端末の会話ログが読まれる。端末ごとに権限を分けるなら、この基盤で行う（今は分けていない）。

**コンテナの中身を整理のために消さない。** 端末名の付かない旧形式のオブジェクトにしか残っていないセッションが4,155 件ある（2026-12-28 時点）。`agent-logs` から読める。

## 秘密

会話本文には秘密が入りうる。このコンテナはローカルログと同じ秘密として扱う。パブリックアクセスは無い。閲覧用の VM も Grafana も置かない。本文のサンプルはここに貼らない。

接続文字列を AI の会話に貼らない。`terraform.tfstate` はアカウントキーを含む。gitignore であり、コミットしない。

## 基盤を作る（全体で 1 回）

Azure のリソースを作る手順。既に基盤があるなら、2 台目以降の端末では行わない（[端末側の設定](#端末側の設定)へ）。

1. `az login` 済みであること。
2. `cp terraform/terraform.tfvars.example terraform/terraform.tfvars` し、`subscription_id` と、全世界で一意な `storage_account_name` を埋める。
3. `cp .env.example .env`
4. `just init`
5. `just plan` を見て、意図した追加だけであることを確認する。
6. `just apply`。保存した plan の destroy が 0 のときだけ適用する。destroy が 1 以上、または要約を読めないときは適用しない。接続文字列は `.env` の空のキーにだけ書く。既に値があるキーは上書きしない。

## 端末側の設定

**端末ごとに要る。** 無いと、その端末の会話ログは上がらず、AI ツールが古いセッションを消した後は戻らない。Windows と WSL は別の端末として、それぞれで行う。Terraform と `az login` は使わない。`terraform.tfstate` はアカウントキーを平文で含むので、ほかの端末へコピーしない。

1. 接続文字列とコンテナ名を用意する。設定済みの端末の `~/.config/agent-logs/config.toml` か `infra/agent-log-archive/.env` から、自分で写す。
2. `agent-logs` を入れ、自分の端末で `agent-logs init` を実行する。保管先の種類は `azure-blob`、保管先の名前は全端末で `main`、端末名は端末ごとに変える。手順は agent-logs の [保管先へ送る](../../agent-compat/logs/agent-logs/README.md#保管先へ送る)。
3. `agent-logs push` を 1 回実行する。この端末の会話の全文が Azure に上がる。
4. [定期実行](../../agent-compat/logs/agent-logs/README.md#定期実行)の手順で、1 日 1 回の `agent-logs push` を登録する。

つながることと件数は `agent-logs pull --dry-run` で確かめる。検索は `agent-logs pull` の後の `agent-logs search --from all`（[ほかの端末のセッションを読む](../../agent-compat/logs/agent-logs/README.md#ほかの端末のセッションを読む)）。

## レシピ

| レシピ       | 内容                                                       |
| ------------ | ---------------------------------------------------------- |
| `just init`  | `terraform init`                                           |
| `just plan`  | `terraform plan`                                           |
| `just apply` | destroy が 0 のときだけ apply し、空の `.env` キーを埋める |
| `just env`   | 接続文字列を空のキーにだけ書く                             |
| `just test`  | Azure も Terraform も使わないユニットテスト                |
