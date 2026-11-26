variable "subscription_id" {
  type        = string
  description = "Blob を置く Azure サブスクリプションの ID。コミットしないので terraform.tfvars にだけ書く"
}

variable "resource_group_name" {
  type        = string
  default     = "rg-agent-log-archive"
  description = "agent-log 用のリソースグループ。ai-logs の rg-ai-logs-archive とは別"
}

variable "storage_account_name" {
  type        = string
  description = "ストレージアカウント名（グローバルに一意、小文字英数字 3〜24 文字）。ai-logs のアカウントとは別"
}

variable "container_name" {
  type        = string
  default     = "sessions"
  description = "正規化 NDJSON の gzip を置くプライベートコンテナ。ai-logs のコンテナ名は使わない"
}

variable "location" {
  type        = string
  default     = "japaneast"
  description = "Azure リージョン（変えると作り直しになる）"
}
