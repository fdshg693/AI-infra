---
type: Plan Step
---

# 最後のステップ

手順は [plan-execution.md「完了後の後片付け」](../../../plans/guides/plan-execution.md#完了後の後片付け最後のステップ) に従う。

## 報告事項

- 同じ端末・リポジトリ・ブランチの 2 つのフォルダでやり取りし、宛先を省いて返信すると、書いた側のフォルダにも自分の返信が出る（前からの動作）。フォルダ名で隠すと、フォルダを送らない古いフックに相手の返信が届かなくなるので、変えていない。全端末のフックを更新した後なら直せる。
- tools のプラン `agent-mailbox-usability` の Step 2 は、`dismiss` に「版を付けて送る」とだけ書いている。実際は `version` と `message_count` の両方が要る（`snooze` も同じ）。CLI を実装する前に直す。
- tools のプラン `agent-mailbox-usability` の Step 4 に書き足す: `match` を 30 件ずつに分けると、この端末を名指しした依頼は、合わない組でも `places` が空で返る。依頼の ID でまとめ、全部の組で空のときだけ「合うフォルダが無い」とみなす。`index` は組ごとの番号。各組で `next_cursor` が `null` になるまで取る。

## 完了記録
