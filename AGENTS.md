@./README.md

## このフォルダだけを開いたとき

アンブレラ（fdshg693/AI）の `infra/` として clone されている前提。共通の手順（Junction・フックの作り方、`_umbrella/` の扱い、2 段階コミット）は [repo-layout](../maintenance/docs/repo-layout.md#サブモジュールを単体で開く)。

- このリポジトリが変更の中心になるプランは `plans/` に書き、[plans/AGENTS.md](plans/AGENTS.md) の運用に従う。
- 各基盤の運用詳細はそのディレクトリの README を見る（ai-logs は [`ai-logs/README.md`](ai-logs/README.md)、azure-speech は [`azure-speech/README.md`](azure-speech/README.md)、agent-log-archive は [`agent-log-archive/README.md`](agent-log-archive/README.md)、skill-tools-telemetry は [`skill-tools-telemetry/README.md`](skill-tools-telemetry/README.md)、agent-mailbox は [`agent-mailbox/README.md`](agent-mailbox/README.md)）。
- `.env`・`terraform.tfvars`・`terraform.tfstate` などのローカル設定と状態は基盤ごとのディレクトリに置く（gitignore 済み）。コミットしない。

- 各基盤の README に「端末側の設定」節を置き、端末ごとに要る設定と手順を書く（要らないなら、そう書く）。基盤を作る手順（全体で 1 回）と分け、ほかの端末に Terraform の状態を持ち込ませない。変えたら、アンブレラの `registry/device-setup.yaml` も直す。
- CLI に保管先を渡す基盤（agent-log-archive など）は、保管先と接続情報を渡すところまでを受け持つ。オブジェクトの名前や中身の形式など、使う CLI の都合は CLI 側の文書に書き、ここに持たない。

## Terraform の共通の検査

`skill-tools-telemetry/` には、templates リポジトリの部品 `terraform-checks` を入れてある。pre-commit（そのフォルダに変更があるコミットだけ）と GitHub Actions でも同じ検査が動く。

- 変えたら、終わる前にそのフォルダで `just check` を通す（AWS の認証は要らない）。規約と直し方は [`.kit/rules.md`](skill-tools-telemetry/.kit/rules.md)。
- `.kit/` と `skill-tools.templates.lock` を直接直さない。検査を直すときは templates の `core/terraform-checks/` を直し、`skill-tools templates update terraform-checks` で取り込む。このフォルダだけの検査は `justfile` の `check-local` に足す。
- ルートの `lefthook.yml` と `.github/workflows/terraform-checks.yml` から検査の呼び出しを外さない。

## AWS の共通規約

aws-study と同じ AWS アカウントを使う。AWS のリソースを作る・変えるときは、private リポジトリ [aws-conventions](https://github.com/fdshg693/aws-conventions) の、`.aws-conventions.toml` の `version` に書いた版に従う（手元の clone で `git show v<版>:README.md` のように読む。アンブレラの `temp/aws-conventions/` のリンクで見えるのは、記録した版ではなく最新の中身）。このリポジトリは公開なので、規約の文書をコピーして置かない。

Terraform を変えたら、このリポジトリのルートで検査する（`@v` の後は `.aws-conventions.toml` の `version` と揃える。規約リポジトリの読み取り権限が要るので、CI には入れない）。

```sh
uvx --from git+https://github.com/fdshg693/aws-conventions@v1.1.0 aws-conventions .
```

- タグ: すべての `provider "aws"` の `default_tags` に `Repo = "AI-infra"`、`RepoPath = "AI-infra/<フォルダ>"` を文字列リテラルで書く。`aws_ce_cost_allocation_tag` は作らない。
- state: アカウントの共有 state バケットに `key = <RepoPath>/<env>/terraform.tfstate` で置く。state バケット・ロックテーブルを作らない。
- アカウント ID・ARN・実バケット名を、コード・tfvars・文書・コミットメッセージに書かない。
- `apply`・`destroy`・state の移行の前に、ユーザーの確認を取る。
