---
type: Plan Step
---

# Step 6: 新しい CLI を推奨版にする

着手の条件: tools のプランの `04-dispatch` までの CLI が `AI-tools` の `main` に入り、タグができていること。

## やること

`RECOMMENDED_CLI` を、`dispatch` の入った版に上げて配る。`MINIMUM_CLI` は変えない。

## 読むべきファイル・実行推奨Grep

- 優先: `agent-mailbox/AGENTS.md` の「CLI の版」、`tests/test_versions.py`

## 触るファイル

### 変更

- `agent-mailbox/lambda/versions.py`

## 決定事項・注意点／落とし穴

- 先に上げると、更新できない端末が警告を受け続ける。push とマージはユーザーが行うので、それまで `paused` にする。

## ルール更新ポイント

- なし。

## 作業単位

- [ ] 推奨版を上げて配る

## 進め方

- **実行主体**: メインエージェント。適用はユーザーの了承を得てから。
