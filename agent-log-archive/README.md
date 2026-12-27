# agent-log-archive

AI コーディングツールの会話ログ（全文）の保管先になる、非公開の Azure Blob コンテナを作り、接続情報を渡す基盤。送る・取る・検索するのは [`agent-logs`](../../agent-compat/logs/agent-logs/README.md) CLI で、オブジェクトの名前と中身の形式も `agent-logs` が決める。

利用イベント（ツール名・トークン数・費用など）を集める [ai-logs](../ai-logs/README.md)（AWS）とは別の基盤で、リソースを共有しない。

ここにある送信・取り込み・検索のスクリプトは、全端末が `agent-logs` に切り替わったら消す（[旧スクリプト](#旧スクリプト切り替え前の端末だけ)）。新しい端末では使わない。

## 渡すもの

| 渡すもの   | 内容                                                                          |
| ---------- | ----------------------------------------------------------------------------- |
| コンテナ   | Azure Blob Storage の非公開のコンテナ 1 つ（Hot / LRS）。全端末で共有         |
| 接続文字列 | ストレージアカウントのキーを含む。`.env` の `AZURE_STORAGE_CONNECTION_STRING` |
| コンテナ名 | 既定は `sessions`。`.env` の `AZURE_STORAGE_CONTAINER`                        |

使う側に要る操作は、オブジェクトの一覧・読み取り・書き込み・削除の 4 つ。

**全端末が同じ接続文字列を使う。** どの端末からも、ほかの端末の分を読み、消せる。接続文字列が 1 台から漏れると、全端末の会話ログが読まれる。端末ごとに権限を分けるなら、この基盤で行う（今は分けていない）。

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
5. 旧スクリプトの定期実行（`agent-log-archive-upload`）がある端末では、スケジューラーから `agent-logs push` が 1 回成功した後に、そのジョブを `timer.yaml` から消して `automation timer sync` で反映する。

検索は `agent-logs pull` の後の `agent-logs search --from all`（[ほかの端末のセッションを読む](../../agent-compat/logs/agent-logs/README.md#ほかの端末のセッションを読む)）。

## 一覧

`just list` はオブジェクトのキーとバイト数だけを出す。本文は出さない。

## レシピ

| レシピ        | 内容                                                           |
| ------------- | -------------------------------------------------------------- |
| `just init`   | `terraform init`                                               |
| `just plan`   | `terraform plan`                                               |
| `just apply`  | destroy が 0 のときだけ apply し、空の `.env` キーを埋める     |
| `just env`    | 接続文字列を空のキーにだけ書く                                 |
| `just upload` | 旧: 全ツールを上げる。`--tool` で 1 つに絞れる                 |
| `just list`   | キーとサイズ                                                   |
| `just daily`  | 旧: アップロードのあと取り込み。スケジュールが呼ぶ             |
| `just ingest` | 旧: 未取り込みのオブジェクトを SQLite へ。`--rebuild` で再構築 |
| `just search` | 旧: ローカル DB を全文検索。ヒットが無いと終了コード 1         |
| `just show`   | 旧: セッションの全文。`claude:SESSION_ID` の形                 |
| `just stats`  | 旧: セッション行のトークンと cost を足す                       |
| `just test`   | Azure も実ログも使わないユニットテスト                         |

## 旧スクリプト（切り替え前の端末だけ）

`agent-logs push` に切り替えていない端末が、切り替えるまで使う。切り替えた端末では使わない。

- 取り込みは `agent-logs` の送った新しい形式（`v2/`）を無視する。切り替えた端末の新しいセッションは、`just search` に出ない。
- 旧形式のオブジェクト（下の「何を上げるか」のキー）は、`agent-logs` からも読める。旧形式にしか残っていないセッションがあるので、コンテナから消さない。

### 何を上げるか

ツールごとに `agent-logs export` を 1 プロセスで実行する。1 セッションは、セッション行とそのセッションの全イベントを 1 オブジェクトにする。フィールド `raw` は export が出さない。`kind: raw` のイベントは残る。

オブジェクトキーは `{tool}/{session_id}/{sha256}.jsonl.gz`。`sha256` は圧縮前 NDJSON のハッシュ。gzip のヘッダ時刻は 0 に固定する。同じハッシュが既にあれば PUT しない。新しいオブジェクトが見えることを確認してから、同じ `{tool}/{session_id}/` の古いキーを消す。検索と容量の正は最新の 1 オブジェクト。削除に失敗した回は、次回の同じセッションで消すところからやり直す。

増分の `--since` は、そのツールの前回成功時刻の 24 時間前。文字列は UTC の ISO 8601 で、末尾は `Z`。終了コード 0 で、読んだセッションを全部置けたときだけ成功時刻を進める。警告（終了コード 2）や途中で切れたセッションでは進めない。初回は `--since` 無し。

セッション id に `/`、`\`、制御文字が含まれるもの、空、`.`、`..`、末尾が空白か `.` のものは上げない。そのツールの成功時刻も進めない。

アップロードと取り込みの標準出力には JSON 行を出さない。失敗時に出るのはキー、ハッシュ、HTTP 状態まで。検索結果を出すのは、手元で `just search` か `just show` を実行したときだけ。スケジュールは検索を呼ばない。

### 旧: 端末の設定

1. `cp .env.example .env` し、`AZURE_STORAGE_CONNECTION_STRING` に接続文字列を入れる。値は、設定済みの端末の `.env` から自分で写す（AI の会話に貼らない）。`AZURE_STORAGE_CONTAINER` も同じ値にする。基盤を作った端末では `just apply` が書いているので、何もしない。
2. `just list` で、つながることを確かめる。
3. ディスクの空きを見てから `just upload`。この端末の会話の全文が Azure に上がる。Antigravity は読取時に SQLite を一時コピーする。初回は数 GB になりうる。ツールを分けるなら `just upload --tool claude`。
4. [毎日](#毎日)の手順で定期実行を登録する。

状態は `temp/`（gitignore）の `state.json`（ツールごとの成功時刻と、セッションの直近ハッシュ）。送信中のファイルは `temp/stage/` に置き、置き終えたら消す。恒久コピーは Blob 側。

### 毎日

`schedule/job.example.yaml` の 1 ジョブを、手元の `workflow/automation/config/timer.yaml` に入れる。

- `timer.yaml` がまだ無い: `job.example.yaml` をそのままコピーして編集する。ただし別の YAML から登録したジョブが端末にあるなら、それも書き写す。
- 既にある: `jobs:` の下に 1 ジョブを**書き足す**。ファイルを置き換えない。`sync` は、渡した YAML に無いジョブを登録解除する。

`command` は OS ごとに次のようにする。スクリプトへの引数は無い。見本の時刻は PC が起動していることの多いローカル 14:00 で、変えてよい。

| OS         | `command`                                                 | 登録先                            |
| ---------- | --------------------------------------------------------- | --------------------------------- |
| Windows    | `powershell.exe … -File <schedule\upload.ps1 の絶対パス>` | タスクスケジューラ                |
| macOS      | `['/bin/sh', '<schedule/upload.sh の絶対パス>']`          | LaunchAgent（GUI ログイン中だけ） |
| Linux・WSL | `['/bin/sh', '<schedule/upload.sh の絶対パス>']`          | systemd `--user` のタイマー       |

登録先は `sync` を実行した OS で決まる。上がるのはその OS から見えるログ。WSL の中で使っている Claude Code などのログは WSL で、Windows 側のツールのログは Windows で登録する。両方で登録してもよい。そのときは各クローンに `.env` を置く（同じ接続文字列でよい）。状態と検索 DB はクローンごとに別になる。

反映は次まで。編集しただけではスケジューラーは変わらない。アンブレラのルートで実行し、`--dry-run` に意図しない削除が無いことを見てから登録する。

```sh
uv run automation timer sync workflow/automation/config/timer.yaml --dry-run
uv run automation timer sync workflow/automation/config/timer.yaml
uv run automation timer run workflow/automation/config/timer.yaml agent-log-archive-upload   # 1 回動かして確かめる
```

`upload.ps1` と `upload.sh` は自分の位置から親を辿って `.umbrella-root` を見つけ、そこをカレントにして `daily` を 1 回実行し、終了コードを返す。`daily` はアップロードのあと取り込みを続け、そのあいだ `temp/run.lock` を離さない。`uv` は PATH から探す。`upload.ps1` は無ければ mise（`%LOCALAPPDATA%\mise\mise.exe`、無ければ `%USERPROFILE%\.local\bin\mise.exe`）から探す。`upload.sh` は無ければ `~/.local/bin`・`~/.cargo/bin`・`/opt/homebrew/bin`・`/usr/local/bin` の `uv`、それも無ければ同じ場所の mise から探す。見つからなければ非 0 で終わり、成功時刻は進まない。

WSL のタイマーは WSL が動いているあいだだけ発火する。止まっていて逃した回は、次に WSL が起動したときに 1 回だけ走る。ログインしていない間も動かすには `loginctl enable-linger "$USER"`。出力は `journalctl --user -u <ユニット名>.service` で見る（ユニット名の求め方は [automation の README](../../workflow/automation/README.md#linux-の復旧)）。

PC がオフの日は、次の成功までそのツールの `--since` が前回のままなので追いつく。`just upload` と `just ingest` も同じロックを使うので、同時には走らない。

### 取り込み

`just ingest` は Blob の `{tool}/{session_id}/{sha256}.jsonl.gz` を読み、`temp/search.sqlite3` に入れる。アップロードが直前に置いた同じハッシュの gzip が `temp/objects/` にあれば、それを読んで Blob からは取らない。読み終えたキャッシュは消す。手元に無いオブジェクトは Blob から取る。

セッションごとに検索へ載る本文は 1 つ。新しさはセッション行の `ended_at`、無ければ `started_at`。同じ時刻なら Blob の Last-Modified が新しい方。それより古いハッシュは本文を入れ替えず、取り込み済みとして記録する。同じハッシュの再実行は何もしない。フィールド `raw` は入れない。`kind: raw` のイベントは入れる。

全文索引は FTS5 の `trigram`（イベントの `text` とセッションの `title`）。日次ジョブは差分だけを入れる。データベースを最初から作り直すときだけ `just ingest --rebuild`。

取り込みの標準出力は件数だけ（`indexed` / `recorded` / `skipped` / `errors`）。本文は出さない。

### 検索

検索はローカルの SQLite だけを見る。ネットワークは使わない。

```sh
just search 日本語
just search 検索 --tool claude
just show claude:SESSION_ID
just stats
```

- 3 文字以上は trigram。3 文字未満（「検索」など）は本文を走査する。既定の `unicode61` は使わない
- ヒットはスニペット。全文はそのセッションを `just show` で見る。結果はファイルに書かない
- ヒットが無いときの終了コードは 1
- `--since` / `--until` は ISO の日付か時刻（UTC、`Z`）。日付だけならその日を含む。`--tool` は 1 ツール、`--project` はプロジェクトパスの部分一致
- `just stats` はセッション行のトークン列と `cost` だけを足す。イベント行は足さない。`null` は 0 にしない。件数は `agent-logs stats` と一致するとは限らない。手元の生ログが残っているあいだの集計は `agent-logs stats`

### データベースを消したとき

`temp/search.sqlite3` は派生データ。消すか壊れたら `just ingest --rebuild` で Blob から作り直す。本文をリポジトリへコピーしない。`temp/` と `*.sqlite3` は gitignore。
