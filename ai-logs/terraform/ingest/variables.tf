variable "token_sha256s" {
  description = "受け付けるトークンの sha256（16 進）。平文は各端末の .env にだけ置く"
  type        = list(string)

  validation {
    condition = length(var.token_sha256s) > 0 && alltrue([
      for hash in var.token_sha256s : can(regex("^[0-9a-f]{64}$", hash))
    ])
    error_message = "token_sha256s に 64 桁の 16 進を 1 つ以上書く（`just ingest-token` が書く）。"
  }
}

variable "budget_email" {
  description = "AWS Budgets の通知先メールアドレス"
  type        = string
}

variable "budget_limit_usd" {
  description = "月額予算（USD）。実績が超えると受信 Lambda を自動で止める"
  type        = number
  default     = 1
}

variable "reserved_concurrency" {
  description = "受信 Lambda の予約同時実行数。費用の上限を決める（5 で最大 50 RPS）。超えた分は 429 になり、Codex のログは失われる"
  type        = number
  default     = 5
}

variable "log_retention_days" {
  description = "ロググループの保持日数"
  type        = number
  default     = 7
}
