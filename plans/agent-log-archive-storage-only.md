---
type: Plan
status: ready
steps: # 上から実行順
  storage-contract: todo # 基盤が渡すものを README に書き、送る側の手順を agent-logs へ案内する
  retire-scripts: todo # 送信・取り込み・検索・定期実行のスクリプトをまとめて消す
  wrap-up: todo
---

# agent-log-archive を保管先だけにする 実装プラン

## やること

`agent-log-archive` を、Azure の保管先を作って接続情報を渡すだけの基盤にする。送る・取る・検索するのは `agent-logs` CLI（agent-compat）に任せ、ここのスクリプトを消す。Azure のリソースと、中のデータは変えない。

着手の条件（ステップごと）:

- **storage-contract**: agent-compat の `plans/agent-logs-remote` の Step 4 で、実際のコンテナへの `push` が成功していること。
- **retire-scripts**: 今 `just daily` を定期実行している全端末で、`agent-logs push` がスケジューラーから 1 回以上成功していること。加えて、同じプランの Step 5 が終わり、検索の索引をどうするかが決まっていること。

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
- `just list`（キーとサイズの一覧）は、基盤の確認用に残すかをこのとき決める。残すなら Azure CLI で足りるかを先に見る。
- `terraform apply` はしない。`.tf` を変えないので、`just plan` で差分が無いことだけを確かめる。
- 端末の `temp/`（`search.sqlite3` は約 5 GB）は git の外にあり、スクリプトを消しても残る。消すのはユーザーが決める。
- `tf_apply.py` は `.env` に接続文字列を書き続ける。`.env` と `registry/local-configs.yaml` の項目は残す。
- `temp/state.json` は `registry/device-setup.yaml` の検査が読んでいる。親プランの registry のステップと続けて行う。

## ルール更新ポイント

- `AGENTS.md`: 基盤は保管先と接続情報を渡すところまでで、使う CLI の都合（キーの形・本文の形式）を持たないこと。

## 進め方

- **実行主体**: メインエージェント。ステップごとに条件を満たすまで `paused` にする。

## 報告事項

## 完了記録
