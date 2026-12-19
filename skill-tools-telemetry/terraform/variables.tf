variable "ingest_key" {
  description = "クライアントが x-ingest-key ヘッダで送るキー。公開クライアントに埋め込むので秘密ではない"
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_-]{16,128}$", var.ingest_key))
    error_message = "ingest_key は英数字・_・- の 16〜128 文字にする。"
  }
}

variable "budget_email" {
  description = "AWS Budgets の通知先メールアドレス"
  type        = string
}

variable "budget_limit_usd" {
  description = "月額予算（USD）。実績が超えると収集 Lambda を自動で止める"
  type        = number
  default     = 1
}

variable "reserved_concurrency" {
  description = "収集 Lambda の予約同時実行数。費用の上限を決める（2 で最大 20 RPS）"
  type        = number
  default     = 2
}

variable "daily_write_units" {
  description = "1 日（UTC）に受け付ける DynamoDB の書き込み単位（1 単位 = 1 KB）"
  type        = number
  default     = 5000
}

variable "event_ttl_days" {
  description = "イベントの保持日数（FB は消さない）"
  type        = number
  default     = 400
}

variable "log_retention_days" {
  description = "ロググループの保持日数"
  type        = number
  default     = 7
}
