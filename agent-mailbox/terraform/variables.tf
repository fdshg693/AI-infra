variable "budget_email" {
  description = "AWS Budgets の通知先メールアドレス"
  type        = string
}

variable "budget_limit_usd" {
  description = "月額予算（USD）。実績が超えるとメールで知らせる（止めはしない）"
  type        = number
  default     = 1
}

variable "throttle_rate" {
  description = "API 全体で毎秒受け付ける件数。叩かれ続けたときの費用はこれに比例する"
  type        = number
  default     = 1
}

variable "throttle_burst" {
  description = "API 全体で瞬間的に受け付ける件数"
  type        = number
  default     = 20
}

variable "log_retention_days" {
  description = "ロググループの保持日数"
  type        = number
  default     = 7
}
