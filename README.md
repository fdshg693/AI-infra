# infra/

アンブレラ（[fdshg693/AI](https://github.com/fdshg693/AI)）で使うインフラの定義（Docker 構成・Terraform）と運用スクリプトの置き場。

ツール（CLI）ではないので `registry/repo-tools.yaml`・`ai-tools.yaml` に登録せず、uv / pnpm のワークスペースにも入れない。公開サイト自身のインフラ（Bicep）はここではなく `site/skills-site/infra/` にある。

## 中身

- [ai-logs](ai-logs/README.md) — Claude Code・Codex CLI の OpenTelemetry ログを集める基盤（さくらのクラウド VM 上の OTel Collector・Loki・Grafana、Azure Blob への日次アーカイブ）
- [azure-speech](azure-speech/README.md) — `azspeech` CLI が使う Azure AI Speech リソース（音声合成・音声認識）の Terraform と、作成・キー設定・削除のレシピ
- [agent-log-archive](agent-log-archive/README.md) — ローカル AI ログの正規化 NDJSON を、非公開の Azure Blob（Hot）へ定期アップロードする
- [skill-tools-telemetry](skill-tools-telemetry/README.md) — `skill-tools` CLI のインストール履歴とフィードバックを受ける収集 API（AWS の Lambda・DynamoDB）の Terraform と Lambda
- [agent-mailbox](agent-mailbox/README.md) — 端末・worktree・リポジトリをまたいで AI と人間が作業依頼をやり取りする API（AWS の CloudFront・HTTP API・Lambda・DynamoDB・Cognito）の Terraform と Lambda

移行前は `tools/infra/` にあった（AI-tools から `git subtree split` で履歴ごと切り出した）。
