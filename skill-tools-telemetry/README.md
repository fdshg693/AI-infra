# skill-tools-telemetry

`skill-tools` CLI（[`tools/skill-tools/`](../../tools/skill-tools/)）が送るインストール履歴とフィードバック（FB）を受ける収集 API の Terraform と Lambda。

```text
skill-tools ──POST /v1/ingest──▶ Lambda Function URL ─▶ 収集 Lambda ─▶ DynamoDB
                                                           ▲ 予約同時実行を 0 にする
AWS Budgets（月 1 USD の実績超過）─▶ SNS ─▶ 停止用 Lambda ──┘
```

## 作るもの

| リソース                             | 名前・設定                                                                                      |
| ------------------------------------ | ----------------------------------------------------------------------------------------------- |
| 収集 Lambda と Function URL          | `skill-tools-telemetry-ingest`（Python 3.14・arm64・128 MB・5 秒・予約同時実行 2、認証 `NONE`） |
| DynamoDB テーブル                    | `skill-tools-telemetry`（オンデマンド）。イベントは 400 日で消え、FB は消えない                 |
| 停止用 Lambda・SNS トピック・Budgets | `skill-tools-telemetry-stopper`・`-budget`・`-monthly`。予算は `RepoPath` タグで絞る            |
| ロググループ                         | Lambda ごとに 1 つ、7 日保持。リクエストの内容・キー不一致・検証エラーは書かない                |

リージョンは ap-northeast-1。タグ・state は AWS の共通規約に従う（[infra/AGENTS.md](../AGENTS.md#aws-の共通規約)）。

## 費用

常時稼働のリソースは無く、通常の利用なら月 0.01 USD 程度。悪用されたときは次の 3 段で抑える。

1. **予約同時実行 2** — 最大 20 リクエスト/秒。超えた分は Lambda が 429 を返す。上限まで 1 か月叩かれ続けた場合の試算は約 19 USD。
2. **1 日の書き込み上限 5,000 単位**（1 単位 = 1 KB、UTC で日が変わる）— 超えたら何も書かずに 429 を返す。重複した再送も数える。
3. **自動停止** — 月の実績が 1 USD を超えると、停止用 Lambda が収集 Lambda の予約同時実行を 0 にする。メールも届く。

自動停止の注意:

- Budgets の更新は 1 日最大 3 回なので、止まるまでに数日分の費用が出ることがある。
- **再開は `just plan` → `just apply`**（予約同時実行が 2 に戻る。停止用ロールのポリシーも更新対象に見えるが、中身は変わらない）。停止中に別の変更を apply しても再開する。
- 通知は予算期間（月）に 1 回だけ。月の途中で再開すると、その月はもう自動では止まらない。

## 認証

共通規約は公開 Web に IdP 認証を求めるが、この API は例外にしている。CLI からの無人送信でログインを挟めず、返すのは件数と検証エラーだけで、保存したデータを読む口は公開していないため。

`x-ingest-key` ヘッダのキーは公開クライアントに埋め込むので、**秘密ではない**。無関係なアクセスを安く断るためのもので、濫用は上の 3 段と検証で抑える。

## 前提

- AWS の認証情報（共有 state バケットと、上のリソースを作る権限）。just・terraform・uv は `mise.toml` で pin 済み。
- `terraform/terraform.tfvars`（gitignore 済み）。`ingest_key` は、配布済みの `skill-tools` に組み込んだ値と同じにする。

## 作成・変更

```sh
cd infra/skill-tools-telemetry
cp terraform/terraform.tfvars.example terraform/terraform.tfvars  # ingest_key と budget_email を埋める
just check   # 整形・validate・テストなど。AWS の認証は要らない
just plan    # 差分を表示し、temp/apply.tfplan に保存する
just apply   # 保存した plan だけを適用する。削除・作り直しを含む plan は拒否する
just info    # URL とテーブル名
```

共有 state バケットに届かないときは、新しいバケットを作らず、別アカウントの認証情報を使っていないかを確かめる。

**Function URL は変えられない。** 収集 Lambda か URL 設定を作り直すと別の URL になり、元に戻せず、配布済みクライアントの既定値が無効になる。両方に `prevent_destroy` を付けているので、関数名の変更など作り直しを伴う変更は避ける。

キーを変えるときは tfvars の `ingest_key` を書き換えて apply する。同時に `skill-tools` の既定値も更新する（古い版は 403 になる）。

## 端末側の設定

送る端末では、`skill-tools` のグローバル設定に `telemetry: {enabled: true}` を書く（0.34.0 から、書いていない端末は送らない）。送信先の URL とキーは `skill-tools` に組み込んである。AWS の認証情報が要るのは、基盤の変更と、届いた記録の[閲覧](#閲覧)だけ。

このフォルダを変えてコミットする端末では、`mise install` をこのフォルダで 1 回実行する。pre-commit が just・terraform・uv を使い、初回は provider の取得にネットワークも使う。検査の内容は [infra/AGENTS.md](../AGENTS.md#terraform-の共通の検査)。

## API

`POST /v1/ingest`、ヘッダ `x-ingest-key`、本文は UTF-8 の JSON `{"records": [...]}`（64 KB・50 件まで）。応答時間は件数にほぼ比例し、10 件で約 0.5 秒、50 件で約 2 秒。フィールドと長さの上限は [`lambda/handler.py`](lambda/handler.py) の `_COMMON_TEXT`・`_TYPE_TEXT` が正本。未知のフィールドは捨てる。

| ステータス | 意味                                                                                            | クライアントの扱い                       |
| ---------- | ----------------------------------------------------------------------------------------------- | ---------------------------------------- |
| 202        | `{accepted, duplicate, rejected: [{index, id, error}]}`。不正なレコードだけを `rejected` に返す | 全件を送信済みにする（再送しない）       |
| 400・413   | リクエスト全体が不正、または大きすぎる                                                          | 同じ内容を再送しない                     |
| 403        | キーが違う                                                                                      | 残して後で送る                           |
| 429        | 1 日の上限、または予約同時実行の超過（本文の形は違う）                                          | 残して後で送る                           |
| 500・502   | 保存の失敗など                                                                                  | 残して後で送る（同じ `id` は重複しない） |

種別（`kind`）は、イベントが `skill`・`hook`・`template`、FB がそれに `tool`・`workflow` を加えたもの。

**種別を足すときは、この API のデプロイを確かめてから、その種別を送る `skill-tools` を公開する。** API が知らない種別は 202 の `rejected` に入り、クライアントは送信済みとして片付ける。再送されないので、先にクライアントを出すと記録が失われる。

テーブルのキーは `pk = <type>#<target>`、`sk = <ISO 時刻>#<id>`。`pk = quota#<日付>` は 1 日の上限のカウンタ。

## 閲覧

FB だけなら `skill-tools feedback list --cloud`（0.35.0 以降）で、手元の FB と合わせて読める。要るのは AWS CLI のログインと、テーブルへの `dynamodb:Scan`（[skill-tools の telemetry.md](../../tools/skill-tools/docs/telemetry.md#届いたフィードバックを読む)）。イベントも含めた全件は次で書き出す。

```sh
just export   # temp/export.jsonl に全レコードを書き出す（FB の本文を含む。gitignore 済み）
```

## 削除

テーブル・収集 Lambda・Function URL は `prevent_destroy` で守っているので、`just destroy` はそのままでは失敗する。`just export` で FB を退避し、`terraform/main.tf` の `prevent_destroy` を外してから実行する。共有 state バケットは消さない。
