@./README.md

## このフォルダだけを開いたとき

アンブレラ（fdshg693/AI）の `infra/` として clone されている前提。共通の手順（Junction・フックの作り方、`_umbrella/` の扱い、2 段階コミット）は [repo-layout](../maintenance/docs/repo-layout.md#サブモジュールを単体で開く)。

- 各基盤の運用詳細はそのディレクトリの README を見る（ai-logs は [`ai-logs/README.md`](ai-logs/README.md)、azure-speech は [`azure-speech/README.md`](azure-speech/README.md)、agent-log-archive は [`agent-log-archive/README.md`](agent-log-archive/README.md)、skill-tools-telemetry は [`skill-tools-telemetry/README.md`](skill-tools-telemetry/README.md)、agent-mailbox は [`agent-mailbox/README.md`](agent-mailbox/README.md)）。
- `.env`・`terraform.tfvars`・`terraform.tfstate` などのローカル設定と状態は基盤ごとのディレクトリに置く（gitignore 済み）。コミットしない。

- 各基盤の README に「端末側の設定」節を置き、端末ごとに要る設定と手順を書く（要らないなら、そう書く）。基盤を作る手順（全体で 1 回）と分け、ほかの端末に Terraform の状態を持ち込ませない。変えたら、アンブレラの `registry/device-setup.yaml` も直す。

## AWS の共通規約

aws-study と同じ AWS アカウントを使う。AWS のリソースを作る・変えるときは、aws-study の `external/README.md` の規約に従う（アンブレラの `temp/aws-conventions/` にシンボリックリンクを張って読む。gitignore 済みなので、無い端末では張り直す）。

- タグ: すべての `provider "aws"` の `default_tags` に `Repo = "AI-infra"`、`RepoPath = "AI-infra/<フォルダ>"` を文字列リテラルで書く。`aws_ce_cost_allocation_tag` は作らない。
- state: アカウントの共有 state バケットに `key = <RepoPath>/<env>/terraform.tfstate` で置く。state バケット・ロックテーブルを作らない。
- アカウント ID・ARN・実バケット名を、コード・tfvars・文書・コミットメッセージに書かない。
- `apply`・`destroy`・state の移行の前に、ユーザーの確認を取る。
