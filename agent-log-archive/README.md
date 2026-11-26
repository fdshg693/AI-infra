# agent-log-archive

この PC の AI コーディングツールのログを、`agent-logs export` の正規化 NDJSON（gzip）として、非公開の Azure Blob へ定期的に上げる。

[ai-logs](../ai-logs/README.md)（OTLP、Loki、Cool の日次アーカイブ、VM）とはリソースグループもストレージアカウントもコンテナも共有しない。検索 DB はここには置かない。上げたオブジェクトを入力にする取り込みは別手順。

## 何を上げるか

ツールごとに `agent-logs export` を 1 プロセスで実行する。1 セッションは、セッション行とそのセッションの全イベントを 1 オブジェクトにする。フィールド `raw` は export が出さない。`kind: raw` のイベントは残る。

オブジェクトキーは `{tool}/{session_id}/{sha256}.jsonl.gz`。`sha256` は圧縮前 NDJSON のハッシュ。gzip のヘッダ時刻は 0 に固定する。同じハッシュが既にあれば PUT しない。新しいオブジェクトが見えることを確認してから、同じ `{tool}/{session_id}/` の古いキーを消す。検索と容量の正は最新の 1 オブジェクト。削除に失敗した回は、次回の同じセッションで消すところからやり直す。

増分の `--since` は、そのツールの前回成功時刻の 24 時間前。文字列は UTC の ISO 8601 で、末尾は `Z`。終了コード 0 で、読んだセッションを全部置けたときだけ成功時刻を進める。警告（終了コード 2）や途中で切れたセッションでは進めない。初回は `--since` 無し。

セッション id に `/`、`\`、制御文字が含まれるもの、空、`.`、`..`、末尾が空白か `.` のものは上げない。そのツールの成功時刻も進めない。

## 秘密

会話本文には秘密が入りうる。このコンテナはローカルログと同じ秘密として扱う。パブリックアクセスは無い。閲覧用の VM も Grafana も置かない。本文のサンプルはここに貼らない。アップロードの標準出力にも JSON 行は出さない。失敗時に出るのはキー、ハッシュ、HTTP 状態まで。

`terraform.tfstate` はアカウントキーを含む。gitignore であり、コミットしない。

## 初回

1. `az login` 済みであること。
2. `cp terraform/terraform.tfvars.example terraform/terraform.tfvars` し、`subscription_id` と、全世界で一意な `storage_account_name` を埋める。ai-logs のアカウント名は使わない。
3. `cp .env.example .env`
4. `just init`
5. `just plan` を見て、意図した追加だけであることを確認する。
6. `just apply`。保存した plan の destroy が 0 のときだけ適用する。destroy が 1 以上、または要約を読めないときは適用しない。接続文字列は `.env` の空のキーにだけ書く。既に値があるキーは上書きしない。
7. ディスクの空きを見てから `just upload`。Antigravity は読取時に SQLite を一時コピーする。初回は数 GB になりうる。ツールを分けるなら `just upload --tool claude`。

状態は `temp/`（gitignore）の `state.json`（ツールごとの成功時刻と、セッションの直近ハッシュ）。送信中のファイルは `temp/stage/` に置き、置き終えたら消す。恒久コピーは Blob 側。

## 毎日

`schedule/job.example.yaml` の 1 ジョブを、手元の `workflow/schedule/ai-schedule/config/jobs.yaml` にコピーする。`script` はこの PC の `schedule/upload.ps1` の絶対パスにする。引数は空。見本の時刻はローカル 04:00 で、変えてよい。

反映は次まで。編集しただけではタスクスケジューラは変わらない。

```sh
uv run ai-schedule sync workflow/schedule/ai-schedule/config/jobs.yaml
```

`upload.ps1` は自分の位置から親を辿って `.umbrella-root` を見つけ、そこをカレントにしてアップロードを 1 回実行し、終了コードを返す。`uv` は PATH、無ければ mise（`%LOCALAPPDATA%\mise\mise.exe`、無ければ `%USERPROFILE%\.local\bin\mise.exe`）から探す。見つからなければ非 0 で終わり、成功時刻は進まない。

PC がオフの日は、次の成功までそのツールの `--since` が前回のままなので追いつく。重複起動は `temp/run.lock` で 1 本にする。あとから足す取り込みも同じロックを使う。

## 一覧

`just list` はオブジェクトのキーとバイト数だけを出す。本文は出さない。

## レシピ

| レシピ        | 内容                                                       |
| ------------- | ---------------------------------------------------------- |
| `just init`   | `terraform init`                                           |
| `just plan`   | `terraform plan`                                           |
| `just apply`  | destroy が 0 のときだけ apply し、空の `.env` キーを埋める |
| `just env`    | 接続文字列を空のキーにだけ書く                             |
| `just upload` | 全ツールを上げる。`--tool` で 1 つに絞れる                 |
| `just list`   | キーとサイズ                                               |
| `just test`   | Azure も実ログも使わないユニットテスト                     |
