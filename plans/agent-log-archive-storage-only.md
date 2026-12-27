---
type: Plan
status: implementing-in-progress
steps: # 上から実行順
  storage-contract: done # 基盤が渡すものを README に書き、送る側の手順を agent-logs へ案内する
  retire-scripts: done # 送信・取り込み・検索・定期実行のスクリプトをまとめて消す
  wrap-up: todo
---

# agent-log-archive を保管先だけにする 実装プラン

## やること

`agent-log-archive` を、Azure の保管先を作って接続情報を渡すだけの基盤にする。送る・取る・検索するのは `agent-logs` CLI（agent-compat）に任せ、ここのスクリプトを消す。Azure のリソースと、中のデータは変えない。

着手の条件（ステップごと）:

- **storage-contract**: 満たした。実際のコンテナへの `agent-logs push` は、2026-12-28 に Mac で成功した。
- **retire-scripts**: 今 `just daily` を定期実行している全端末で、`agent-logs push` がスケジューラーから 1 回以上成功していること。Mac は 2026-12-28 に切り替えた。旧スクリプトを動かす端末はもう無いと、同日にユーザーが確認した。検索の索引は作らないと決まった（下の「agent-logs 側の結果」）。

## 読むべきファイル・実行推奨Grep

- 優先: `agent-log-archive/README.md`・`justfile`、`scripts/tf_apply.py` — `upload.py` の関数を使っている所
- 優先: `AGENTS.md` の「端末側の設定」の決まり
- Grep: `agent-log-archive`（アンブレラ全体）— 残る参照

## 触るファイル

### 変更

- `agent-log-archive/README.md`・`justfile`・`.env.example`・`scripts/tf_apply.py`・`tests/`
- `README.md`・`AGENTS.md` — 説明

### 削除

- `agent-log-archive/scripts/upload.py`・`ingest.py`・`search.py`、`schedule/`、`requirements.txt`、`tests/test_upload.py`・`test_ingest.py`

## 決定事項・注意点／落とし穴

- README に書く「渡すもの」は、非公開のコンテナ・接続文字列・コンテナ名と、要る操作（一覧・読み・書き・消す）だけ。オブジェクトの名前と中身の形式は `agent-logs` が決める。
- `ingest.py`・`search.py` は `upload.py` を import している。送信だけを先に消すと取り込みと検索が壊れるので、1 つのステップでまとめて消す。
- `tf_apply.py` は `upload.py` の `merge_env_file` などを使っている。消す前に `tf_apply.py` 側へ移す。
- `just list`（キーとサイズの一覧）は残さない。つながることと件数は `agent-logs pull --dry-run` で確かめられる。
- `terraform apply` はしない。`.tf` を変えないので、`just plan` で差分が無いことだけを確かめる。Mac には `terraform.tfstate`・`terraform.tfvars` が無く実行できないので、基盤を作った端末で行う（2026-12-28 に確認）。
- 端末の `temp/`（`search.sqlite3` は約 5 GB）は git の外にあり、スクリプトを消しても残る。消すのはユーザーが決める。
- `tf_apply.py` は `.env` に接続文字列を書き続ける。`.env` と `registry/local-configs.yaml` の項目は残す。
- `temp/state.json` は `registry/device-setup.yaml` の検査が読んでいる。親プランの registry のステップと続けて行う。

### agent-logs 側の結果（2026-12-28、Mac）

- 索引は作らない。写し 7,377 セッション（10,167 オブジェクト、556 MB）を走査する `search` は 15〜19 秒、手元のログも合わせた `--from all` は約 45 秒で、決めておいた上限の 60 秒に収まった。
- `just search` には、切り替えた端末の新しいセッションが入らない（`ingest.py` は `v2/` を無視する）。代わりは `agent-logs pull` の後の `agent-logs search --from all`。README の案内もこれに替える。
- 旧形式のオブジェクト（`{ツール}/{セッション ID}/{sha256}.jsonl.gz`。端末の情報が無い）は残っていて、`agent-logs` から読める。**旧形式にしか残っていないセッションが 4,155 件あり、消すと失われる。** `v2` と重なる分も含め、消すかどうかはユーザーが決める。このプランでは消さない。
- 全端末が同じ接続文字列を使うので、どの端末からも、ほかの端末の分を読み、消せる。端末ごとに権限を分けるなら、この基盤の仕事になる。今は分けない。README の「渡すもの」に、この性質を書く。

## ルール更新ポイント

- `AGENTS.md`: 基盤は保管先と接続情報を渡すところまでで、使う CLI の都合（キーの形・本文の形式）を持たないこと。

## 進め方

- **実行主体**: メインエージェント。ステップごとに条件を満たすまで `paused` にする。

## 報告事項

- [ ] `registry/device-setup.yaml` の `agent-log-archive` は、まだ旧スクリプトの `.env` と `temp/state.json` を見る。README の手順どおり切り替えた端末でも不足と出る。直すのは親プランの registry のステップ
- [ ] `just plan` は未実行。Mac に Terraform の状態が無い。`.tf` は変えていないので差分は出ないはずだが、基盤を作った端末で確かめる
- [ ] `workflow/plans/automation-run-history` の `99-wrap-up.md`・`01-run-history.md` は、もう無い `agent-log-archive-upload` のジョブの確認を待っている。`plans/cline-cursor-transition/03-decide-and-split.md` は、消した `upload.py` を読む対象にしている
- [ ] 端末の `agent-log-archive/temp/`（Mac は `search.sqlite3` が約 5 GB）を消すかは、ユーザーが決める。`temp/state.json` は、親プランの registry のステップが終わるまで `registry/device-setup.yaml` の検査が読む

## 完了記録
