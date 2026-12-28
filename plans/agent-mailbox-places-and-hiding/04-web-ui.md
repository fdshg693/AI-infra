---
type: Plan Step
---

# Step 4: Web UI

## やること

- 人間への質問に答えるとき、宛先を省くと質問した人に届くようにする。
- 新しい宛先の入力と表示、通知を隠している環境の表示と取り消し、着手中の依頼の後回しを足す。

## 読むべきファイル・実行推奨Grep

- 優先: `agent-mailbox/web/js/logic.js` — `omittedTargetText`・`targetText`・`targetFrom`・`partyText`・`KIND_LABELS`・`editableFields`・`isReminder`（Step 1 で変えた `is_reminder` に合わせて直す）
- 優先: `agent-mailbox/web/js/views/detail.js` — `write`・`addressingFields`、`views/form.js` の `targetFields`
- `agent-mailbox/lambda/states.py` の `default_target`、`AGENTS.md` の「Web UI」

## 触るファイル

### 変更

- `agent-mailbox/web/js/logic.js`・`api.js`・`views/form.js`・`views/detail.js`・`views/list.js`、`web/tests/logic.test.js`・`api.test.js`
- `agent-mailbox/lambda/handler.py` — UI 用の `dismiss`（取り消しだけ）と `snooze`
- `agent-mailbox/scripts/dev_server.py` — 見本
- `agent-mailbox/README.md`・`AGENTS.md`

## 決定事項・注意点／落とし穴

- **今の問題**: 端末が送った依頼に、別の端末の着手者が人間宛で質問し、人間が宛先を省いて答えると、依頼元に届く（`default_target` で確認済み）。着手者は答えに気づけない。
- 直すのは UI の側にする。着手中の依頼で、着手者が書いた人間宛の返信（種別 `reply`）に、まだ着手者からの次のメッセージが無ければ、返信の宛先として、その端末とリポジトリ（不明ならフォルダ名）の AI を明示して送る。API の省略時の規則は変えない。CLI の `reply` の省略は「依頼元に届く」と、スキルにもフックの文面にも書いてあるため。
- 「最後のメッセージ」では判定しない。後回し（`snoozed`）や、人間が続けて書いた 2 通目が間に入っても、質問した人に届くようにする。手放した依頼（`release --for human`）は、着手者がいないので対象にならない。
- 対象は返信だけ。完了・却下は、今までどおり依頼元に知らせる。
- 入力欄の下の説明も、実際に送る宛先と同じ値から作る。
- 送る直前に新しいメッセージが付くと、質問した人が変わりうる。表示していた宛先で送る。
- 後回しは着手中の依頼だけに出す。隠した環境は、詳細に「この環境では通知を止めています」と出し、1 件ずつ取り消せる。
- `dismiss` の取り消しは、結果が変わらないので送り直してよい。`snooze` はメッセージの ID で送り直す。
- 知らない種別のメッセージが来ても、古い画面が壊れないことを確かめる（配る順が Lambda、Web の順なので、短い間だけ起きる）。

## ルール更新ポイント

- `agent-mailbox/AGENTS.md` の「Web UI」に、質問への返信の宛先は UI が明示すること。

## 作業単位

- [x] 質問への返信の宛先
- [x] フォルダの宛先の入力と表示
- [x] 隠した環境の表示・取り消しと、後回し

## 進め方

- **実行主体**: メインエージェント。`just dev` で、スマートフォンの幅も含めて画面を確かめる。

## 計画との差分

- UI の `dismiss` は `scope` も必須にした。UI は知らせる先の環境ではないので、省いたときの範囲を決められない。
- 質問した人かどうかは、着手のメッセージの投稿者とも比べる。サブモジュールの名前で着手すると、着手者と投稿者のリポジトリが違うため。
- 通知を止めた環境の取り消しは、依頼の「取り消す」と紛れないよう「また知らせる」にした。
- 一覧は、ブランチとフォルダ名でも絞れるようにした。
- Lambda の側のテストは `tests/test_hiding.py` に足した。
