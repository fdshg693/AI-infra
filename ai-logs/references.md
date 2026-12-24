# 参考資料

再調査の手間を減らすための、URL と要点のまとめ。調査日は、書いていなければ 2026-07-08。各ツールの仕様は変わるので、使う前に一次情報で確かめる。

## Claude Code の OTel テレメトリ

- <https://code.claude.com/docs/en/monitoring-usage> — 公式ドキュメント。一次情報はここ。
  - 有効化には `CLAUDE_CODE_ENABLE_TELEMETRY=1` が必須。他の `OTEL_*` は単体では無視される
  - `OTEL_LOGS_EXPORTER=otlp` / `OTEL_METRICS_EXPORTER=otlp` / `OTEL_TRACES_EXPORTER`（トレースは `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1` も必要な beta 機能）
  - `OTEL_EXPORTER_OTLP_ENDPOINT` / `OTEL_EXPORTER_OTLP_PROTOCOL`（`grpc` / `http/json` / `http/protobuf`）、信号別に `_METRICS_ENDPOINT` / `_LOGS_ENDPOINT` / `_TRACES_ENDPOINT` で個別上書き可
  - 送信内容の詳細度は `OTEL_LOG_USER_PROMPTS` / `OTEL_LOG_ASSISTANT_RESPONSES` / `OTEL_LOG_TOOL_DETAILS` / `OTEL_LOG_TOOL_CONTENT` / `OTEL_LOG_RAW_API_BODIES` で個別制御
  - メトリクス8種（`claude_code.session.count`, `claude_code.token.usage`, `claude_code.cost.usage` 等）、イベント20種超（`claude_code.user_prompt`, `claude_code.tool_result`, `claude_code.mcp_server_connection` 等）の一覧はリポジトリ内 [`skills/plugins/cc-knowledge/skills/claude-code-debugging/otel-reference.md`](../../skills/plugins/cc-knowledge/skills/claude-code-debugging/otel-reference.md) に整理済み
  - **注意**: `OTEL_*` 環境変数は Bash ツール・hook・MCP サーバーなどの子プロセスには伝播しない（CLI本体のイベントのみ計装される）
  - 組織全体へ強制するには managed settings の `env` キーを使う（本基盤では、`settings.json` を同期する端末だけで使う）
  - 2026-11-18 再確認（Claude Code 2.1.325）: 公式の Monitoring 節を `skills/plugins/cc-knowledge/skills/claude-code-docs/output/llms-full.txt`（2026-11-17 取得）で読み、届いた実データと照合した。本基盤で何が届くかは [docs/telemetry-data.md](docs/telemetry-data.md)、クライアント設定は [docs/client-setup.md](docs/client-setup.md)
  - `~/.claude/settings.json` の `env` は CLI と VS Code 拡張で共有され、プロセスの環境変数より優先される。VS Code 拡張の `claudeCode.environmentVariables` について公式は「共有設定は Claude Code settings を使う」としている
  - 本文・ツール詳細の既定の伏せ方（`<REDACTED>`、`custom` / `mcp` / `mcp_tool` のプレースホルダ、`mcp_server_connection` の `server_name` 省略）と `OTEL_METRICS_INCLUDE_*` がイベントにも効く点は同じ節の "Security and privacy" / "Detailed MCP logging" / "Cardinality" の各項

## Codex CLI の OTel テレメトリ

- <https://openai.com/index/running-codex-safely> — OpenAI公式ブログ。Codex は OTel ログ export でユーザープロンプト・ツール承認判断・ツール実行結果・MCPサーバー利用・ネットワークプロキシ許可/拒否イベント等を送信可能。SIEM集約が公式ユースケースとして明記されている
- <https://victoriametrics.com/blog/vibe-coding-observability> — Codex含む複数ツールの比較記事。`~/.codex/config.toml` の `[otel]` セクション例あり
  ```toml
  [otel]
  environment = "production" # 既定は "dev"
  log_user_prompt = false    # 既定でプロンプト本文はredact
  [otel.exporter.otlp-http]
  endpoint = "https://your-collector:4318"
  protocol = "binary"
  [otel.trace_exporter.otlp-http]
  endpoint = "https://your-collector:4318"
  protocol = "binary"
  ```
  - **Codexはログとトレースのみ対応、メトリクスは非対応**（メトリクスが要るならログから自前集計）
  - 標準属性: `service.name`（`codex_cli_rs`固定）, `conversation.id`, `app.version`, `model`, `auth_mode`, `user.email` 等
- <https://grafana.com/docs/grafana-cloud/monitor-infrastructure/integrations/integration-reference/integration-openai-codex> — Grafana Cloud公式インテグレーション。`~/.codex/config.toml` からOTLP HTTPで送信する構成（Grafana Cloud向けだが自前Collectorにも応用可）
- <https://signoz.io/docs/codex-monitoring> — SigNoz向けだが `otlp-grpc` エクスポータ設定例が具体的で参考になる
- <https://docs.oodle.ai/ai-agent-observability/codex> — イベント種別一覧（`codex.conversation_starts`, `codex.user_prompt`, `codex.tool_decision`, `codex.tool_result` 等）とメトリクス種別（トークン使用量をユーザー別/モデル別/サーフェス別に分解）

## GitHub Copilot の OTel / 監査ログ（v1では対象外・参考）

- <https://code.visualstudio.com/docs/agents/guides/monitoring-agents> — VS Code公式ドキュメント。Copilot CLI・Chat拡張のOTel設定は `github.copilot.chat.otel.*` 系のsettingsで行う（既定エクスポータは `otlp-http`、`otlp-grpc`/`console`/`file` にも切替可）。認証ヘッダは `OTEL_EXPORTER_OTLP_HEADERS` 環境変数でのみ設定可能
- <https://github.com/github/copilot-cli/issues/2934> — Copilot CLI (`copilot monitoring`) の未解決issue。`COPILOT_OTEL_EXPORTER_TYPE` は `otlp-http`/`file` のみ対応、`OTEL_EXPORTER_OTLP_PROTOCOL` は無視されprotobuf非対応（2026年時点でJSON固定）
- <https://github.com/github/copilot-cli/issues/2471> — 「Claude Codeとの機能パリティが欲しい」というfeature request。自律的なheadless実行時の実行履歴確認ニーズが背景
- <https://docs.github.com/en/copilot/how-tos/administer-copilot/manage-for-enterprise/review-audit-logs> — 公式ドキュメント。組織のAudit Logは Enterprise/Business プラン前提、かつ**ローカルのプロンプト内容は含まれない**（別途カスタムhookでの送信が必要と明記）。保持期間180日、SIEMへのストリーミング推奨
- <https://github.com/orgs/community/discussions/190671> — Audit Log APIの実務的な使い方（`action:copilot` フィルタ、CSV export、REST API取得例）
