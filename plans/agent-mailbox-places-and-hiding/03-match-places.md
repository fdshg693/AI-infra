---
type: Plan Step
---

# Step 3: 複数の場所との照合

## やること

`POST /api/device/match` を足す。端末のフォルダの一覧を受け取り、この端末が扱える未着手の依頼と、それぞれが合うフォルダを返す。

## 読むべきファイル・実行推奨Grep

- 優先: `agent-mailbox/lambda/mailbox.py` の `inbox`、`states.py` の `matches`・`is_told`・`is_reminder`
- 優先: `agent-mailbox/lambda/handler.py` — `ROUTES`・`MAX_REQUEST_BYTES`
- `agent-mailbox/tests/test_auth.py` — 全経路が未認証で 401 になるテスト

## 触るファイル

### 変更

- `agent-mailbox/lambda/mailbox.py`・`states.py`・`handler.py`・`validate.py`
- `agent-mailbox/README.md`・`AGENTS.md`

### 新規

- `agent-mailbox/tests/test_match.py`

## 決定事項・注意点／落とし穴

- 入力は `places`（セッションの並び。30 件まで）。結果は依頼ごとに、合う場所の番号・その場所に `origin` で合ったかサブモジュールで合ったか・リマインドか・この端末で隠した記録があるか、を付ける。
- 返すのは未着手の依頼だけ。着手した依頼への返事は、CLI が自分の記録から依頼を直接読む。人間宛・時刻前は、`inbox` と同じ判定で除く。判定の関数を分けて共有し、写さない。
- どの場所にも合わない依頼は、宛先にこの端末の名前があるときだけ、合う場所を空にして返す。CLI が「登録したフォルダが無い」と出すため。
- 隠した記録の判定は `states.hides`・`is_over` を使う（Step 2）。
- 隠した依頼は、場所を問わず印を付けて返し、起動しないと決めるのは CLI にする。範囲に端末の指定が無いか、この端末を指す有効な記録が 1 つでもあれば印を付ける。アンブレラで後回しにした依頼が、サブモジュール単体の clone で起動するのを防ぐ。
- リポジトリの条件が無い依頼は、全部の場所に合う。どれを選ぶかは CLI が決める。
- 件数は 50 件までにし、古い順に返す。残りがあれば続きの位置を返す。起動できない古い依頼が溜まっても、新しいものを見られるようにするため。
- 読むだけで、着手も既読もしない。

## ルール更新ポイント

- `agent-mailbox/AGENTS.md`: `match` と `inbox` は同じ判定を使うこと。

## 作業単位

- [x] 判定の共有と `match` の経路
- [x] 文書

## 進め方

- **実行主体**: メインエージェント。

## 計画との差分

- `places` の `cwd` は必須にした。無いと古いクライアントの扱いになり、フォルダの条件が無視されて、違う場所で起動する。
- 隠した記録は、有無だけでなく中身（`hidden`）を返す。CLI が見送る理由と期限を出せるようにするため。
- テストは `test_match.py` に分けた。
