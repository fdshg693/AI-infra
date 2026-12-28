---
type: Plan
status: implementing-in-progress
steps: # 上から実行順
  adopt: done # skill-tools-telemetry に入れて差分を合わせ、infra の pre-commit と CI につなぐ
  notify: paused # 新しい版の通知を足す（部品が公開の main に入ってから）
  wrap-up: todo
---

# `skill-tools-telemetry` を Terraform の共通の検査に合わせる 実装プラン

## やること

`skill-tools-telemetry/` に、テンプレート `terraform-checks`（秘密を含みうるファイル・整形・`validate`・provider の lock の検査）を入れる。今との差分を合わせ、`infra` の pre-commit と CI で守らせる。`.tf` とデプロイ済みのリソースは変えない。

着手の条件: templates リポジトリの `plans/repo-kits` の Step 7（部品の切り出しと、サブフォルダへの対応）が終わっていること。部品の形が決まったら、下の一覧を確かめて `ready` にする。

## 読むべきファイル

- 優先: 部品の `guides/adopt.md`（templates の `core/terraform-checks/`。Step 7 で作る）— 差分の見つけ方と合わせ方
- 優先: [skill-tools-telemetry/README.md](../skill-tools-telemetry/README.md) — 作り直せない Function URL と `prevent_destroy`
- 優先: [lefthook.yml](../lefthook.yml) と、アンブレラの [submodule.yml](../../maintenance/lefthook/submodule.yml) — 今の pre-commit
- [ci-policy](../../maintenance/docs/ci-policy.md) — CI を足すときの決まり

## 触るファイル

- 新規 `skill-tools-telemetry/.kit/`・`skill-tools-telemetry/skill-tools.templates.lock`（どちらも `skill-tools` が書く）
- 新規 `skill-tools-telemetry/mise.toml` — CI が使う `just`・`terraform`・`uv` の版
- 新規 `.github/workflows/terraform-checks.yml`・`terraform-checks-update.yml` — `infra` で最初の CI
- 変更 `skill-tools-telemetry/.gitignore`・`skill-tools-telemetry/justfile`・`skill-tools-telemetry/README.md`
- 変更 `.gitignore`（`.skill-tools/` は既にある。足りない行だけ）・`lefthook.yml`・`AGENTS.md`

## 決定事項・注意点／落とし穴

2026-12-28 に使い捨ての clone で調べた差分と、その扱い。

| 差分                                                                                                                                        | 扱い                                                                                                            |
| ------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| 直下の `*.tfstate`・`*.tfvars`・`*.tfplan`・`.terraform/` など、`terraform/` の `*.tfvars.json`・`tfplan`・`.env.*`・`*.key` が無視されない | `.gitignore` に足す。今、追跡されている該当ファイルは無い                                                       |
| `justfile` に検査の入口が無い                                                                                                               | 部品を読み込み、`check` と `check-local` を足す。`check-local` は今の `test`（約 2 秒）を呼ぶ。今のレシピは残す |
| 検査が pre-commit にも CI にもつながっていない                                                                                              | `infra` のルートでつなぐ                                                                                        |
| 構成が `terraform/` にある                                                                                                                  | 動かさない。部品の側が見つける                                                                                  |
| 整形・`validate`・provider の lock                                                                                                          | 既に合っている                                                                                                  |

- **`backend/prod.hcl` は追跡したままにする。** バケット名もアカウント ID も入っていない。検査の対象の名前でもない。
- **`plans/`・`decisions/`・スキル・フックは入れない。** プランは `infra/plans/` に、フックはアンブレラにある。
- **AWS の共通規約の検査は `check-local` に入れない。** 規約リポジトリの読み取り権限が要り、[AGENTS.md](../AGENTS.md#aws-の共通規約)でも CI に入れないと決めている。今までどおり手で実行する。
- **pre-commit の影響**: `skill-tools-telemetry/` に変更があるコミットだけで動かす。先に動いて、落ちると共有のフックは動かない。`infra` は Windows でもコミットするので、Windows でも動くかを確かめる。動かないなら、そのフォルダのコミットが止まることをユーザーに伝えて扱いを決める。
- **CI**: AWS の認証情報は渡さない。アンブレラが無くても動く形にする。`mise-action` には `working_directory: skill-tools-telemetry` を渡す（`working-directory` は `uses:` に効かない）。必須のチェックにはしない（provider の配布元の障害で止まるため）。
- **版のずれ**: `mise.toml` はアンブレラの版に合わせる。ずれはアンブレラの `just versions-check` で見る。
- **道具の準備**: フォルダに `mise.toml` が増えるので、端末ごとに `mise trust && mise install` が 1 回要る。`README.md` の「端末側の設定」に書き、アンブレラの `registry/device-setup.yaml` に足すかを確かめる。
- **新しい版の通知**: 部品が公開の `main` に入る前に足すと、`not-in-catalog` で毎週失敗する。入ってから足す。

## ルール更新ポイント

- [AGENTS.md](../AGENTS.md): `.kit/` を直接直さないこと、検査の入口（`just check`）、入れてあるフォルダ

## 進め方

- **実行主体**: メインエージェント。
- `adopt` は、つなぎまで含めて 1 コミットにする。部品の検査はつなぎの有無も見るので、分けると途中のコミットで `just check` が落ちる。
- 検証: `just check` が通る。`git diff` で `.tf` と provider の lock に変更が無い。変更の無いほかのフォルダのコミットで検査が動かない。GitHub Actions は push の後に見る（push はユーザーの指示で行う）。
- `apply`・`destroy` は行わない。
- 分かったことは templates の `plans/repo-kits` の Step 5 にも書く。

## 計画との差分

- `terraform/` だけに効いていた `.gitignore` の行は、フォルダ全体に効く行に置き換えた。`infra/.gitignore` は変えていない。
- 部品の 1.0.1（案内の改善）も取り込んだ。

## 中断メモ

- **済んだこと**: `adopt`（`5ed8aec`）、1.0.1 への更新（`0a7b70f`）、GitHub Actions での確認（`mac` は成功、整形を崩した使い捨てのブランチは失敗）
- **残り**: `terraform-checks-update.yml` の追加
- **次にやること**: 部品の `guides/adopt.md` の例を写して `infra` の `main` に入れ、手動で動かす（`workflow_dispatch` は、既定のブランチにあるワークフローしか動かせない）
- **再開条件**: templates の `main` に部品が入り、アンブレラの `main` のポインタもそれを指した後。`skill-tools-telemetry/` で `uv run --no-project --python 3.13 .kit/check_update.py` が `not-in-catalog` を出さなければ満たしている（2026-12-28 の時点では出る）

## 報告事項

- Windows では動かしていない。動かないと、Windows の端末では `skill-tools-telemetry/` を含むコミットが止まる。

## 完了記録
