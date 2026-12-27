---
type: Plan Step
---

# Step 1: フォルダの宛先

## やること

宛先に `folder`（名前）と `path`（パス）、セッションに `cwd` と `root` を足し、照合する。一覧をブランチとフォルダでも絞れるようにする。

## 読むべきファイル・実行推奨Grep

**照合と宛先の規則（優先度: 高）**

- `agent-mailbox/lambda/validate.py` — `Session`・`target`・`session`
- `agent-mailbox/lambda/states.py` — `matches`・`_is_sender`・`_is_reminder`・`default_target`・`is_told`・`already_claimed`
- `agent-mailbox/tests/test_mailbox.py` — `test_default_target` と、照合のテスト

**一覧と索引（優先度: 中）**

- `agent-mailbox/lambda/mailbox.py` の `listing`、`terraform/main.tf` の `non_key_attributes`（`target`・`sender`・`claimer` は丸ごと載っている）

## 触るファイル

### 変更

- `agent-mailbox/lambda/validate.py`・`states.py`・`mailbox.py`・`handler.py`
- `agent-mailbox/tests/helpers.py`
- `agent-mailbox/README.md`・`AGENTS.md`

### 新規

- `agent-mailbox/lambda/folders.py` — パスの正規化と比較
- `agent-mailbox/tests/test_folders.py`

## 決定事項・注意点／落とし穴

- `folder` は、`root` か `cwd` の最後の名前と一致すれば合う。パスの区切りを含む値は断る。
- `path` は、`cwd` がそのパスか、その下なら合う。文字列の前方一致ではなく、区切りの単位で比べる（`/a/b` は `/a/bc` に合わない）。`device` の無い `path` は断る。パスは端末ごとに違うため。
- `..` か `.` の要素を含む `path` は断る。`folder`・`path` とも、比べる前に Unicode を NFC にそろえる（macOS の日本語名のため）。
- パスの正規化はサーバーだけが持つ。区切りを `/` にそろえ、末尾の区切りを除く。ドライブ文字で始まるパスは、大文字と小文字を区別しない（`folder` の比較も、セッションが Windows のパスなら同じ）。それ以外は区別する。
- セッションに `cwd` の項目が**無い**ときは、`folder`・`path` の条件を無視して合うことにする。項目があって `null` のときは合わない。
- `party` に、フォルダ名（`root` の名前。無ければ `cwd` の名前）を足す。パスの全体は保存しない。
- 送信元か着手者のリポジトリが不明なときだけ、`default_target` の宛先にフォルダ名を足す。リポジトリが分かるときは今のまま（worktree は返信の頃に消えていることがある）。
- `_is_sender` は、リポジトリとブランチで区別できないときに、フォルダ名でも区別する。`is_told` の「自分が書いたものは出さない」も、フォルダ名が両方にあって違えば、別の場所とみなす。同じブランチを開いた 2 つの clone で、返信が隠れるのを防ぐ。
- 着手中の表示（`for_session`）は、着手者のリポジトリが不明だと端末の全セッションに出る。フォルダ名があれば、それが合う所だけに絞る。
- `_is_reminder` は、フォルダの条件が送信元と同じか、無いときだけリマインドとみなす。`path` 宛は、端末とリポジトリが送信元と同じならリマインドとみなす。
- 着手者の記録・`already_claimed` の `maybe_self` も、フォルダ名があれば比べる。
- 古い依頼にはフォルダ名が無い。無い値は「不明」として、今の結果を変えない。

## ルール更新ポイント

- `agent-mailbox/AGENTS.md` の「宛先と通知」に、照合の規則と古いクライアントの扱い。

## 作業単位

- [x] 検査と照合（古いクライアントの扱いを含む）
- [x] `party` のフォルダ名と、省略時の宛先・自分の書いたものの判定
- [x] 一覧の絞り込みと文書

## 進め方

- **実行主体**: メインエージェント。

## 計画との差分

- パスの正規化と比較は、`repos.py` と同じ形の新しいモジュール `folders.py` に分けた。
- 絶対パスでない `path` も断る。どこにも合わないため。
