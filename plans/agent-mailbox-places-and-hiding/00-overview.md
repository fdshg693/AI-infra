---
type: Plan
status: implementing-in-progress
steps: # 上から実行順
  01-folder-targets: done
  02-hide-notices: done
  03-match-places: done
  04-web-ui: done
  05-deploy: done
  06-recommend-cli: todo
  99-wrap-up: todo
---

# agent-mailbox のフォルダ宛・通知の停止・振り分け 実装プラン - 概要

## 要件

- 宛先を、フォルダ名と作業フォルダのパスでも絞れるようにする。
- 環境（リポジトリ・端末など）ごとに、依頼の通知を止められるようにする。期限なし（関係ない）と期限つき（後で）の両方。その環境宛の新しいメッセージは、また知らせる。
- 1 台の端末の複数のフォルダについて、どの依頼がどこに合うかを 1 回で返す。CLI の `dispatch` が使う。
- Web UI をこれに合わせ、人間が質問に答えたときの既定の宛先を、質問した人にする。

全体の目的は tools のプラン [agent-mailbox-usability](../../../tools/plans/agent-mailbox-usability/00-overview.md)、リポジトリ間の順序はアンブレラの親プラン [agent-mailbox-usability-rollout](../../../plans/agent-mailbox-usability-rollout.md) にある。着手の条件: tools の `01-usecases` が終わっていること。

## 実装ステップ

1. [01-folder-targets.md](01-folder-targets.md) — 宛先とセッションにフォルダを足す
2. [02-hide-notices.md](02-hide-notices.md) — 通知を環境ごとに隠す
3. [03-match-places.md](03-match-places.md) — 複数の場所との照合
4. [04-web-ui.md](04-web-ui.md) — Web UI
5. [05-deploy.md](05-deploy.md) — 配って確かめる
6. [06-recommend-cli.md](06-recommend-cli.md) — 新しい CLI を推奨版にする
7. [99-wrap-up.md](99-wrap-up.md) — 報告事項と完了記録

## 主要な決定事項

| 決定                                                                                 | 理由                                                                                                                                                            |
| ------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 古い CLI とフックが、今のまま動く変更だけにする                                      | 端末ごとに更新の時期が違う。最低版は上げない                                                                                                                    |
| 隠した環境の一覧は、依頼の本体（`meta`）に持つ                                       | `inbox` は、索引で選んだ候補を必ず本体で判定し直す。読み取りが増えず、「書き込みは `store.commit` を通す」決まりのまま競合を扱える。索引も Terraform も変えない |
| フォルダの情報を送らない古いクライアントには、フォルダの条件が無いものとして知らせる | 黙って届かないより、余分に届くほうがよい                                                                                                                        |

## 変更/新規ファイル一覧

### 変更

- `agent-mailbox/lambda/validate.py`・`states.py`・`mailbox.py`・`handler.py`・`versions.py`
- `agent-mailbox/web/js/logic.js`・`api.js`・`views/form.js`・`views/detail.js`・`views/list.js`
- `agent-mailbox/tests/`・`web/tests/logic.test.js`
- `agent-mailbox/README.md`・`AGENTS.md`

### 新規

- `agent-mailbox/lambda/folders.py`・`agent-mailbox/tests/test_folders.py`・`test_hiding.py`・`test_match.py`

## ルール更新ポイント

- `agent-mailbox/AGENTS.md`: 「状態遷移」に `snooze`、「宛先と通知」に、フォルダの照合・古いクライアントの扱い・隠す判定と解ける条件・`match` が `inbox` と同じ判定を使うこと。

## 進め方

- **実行主体**: メインエージェントが `steps` の順に進める。`05-deploy` の適用は、ユーザーの了承を得てから行う。
