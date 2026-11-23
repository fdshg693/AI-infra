variable "subscription_id" {
  type        = string
  description = "Speech リソースを置く Azure サブスクリプションの ID。コミットしないので terraform.tfvars にだけ書く"
}

variable "resource_group_name" {
  type        = string
  default     = "rg-azspeech"
  description = "Speech リソース専用のリソースグループ。skills-site の RG（rg-ai-skill-catalog）とは別にして、destroy で巻き込まないようにする"
}

variable "account_name" {
  type        = string
  description = "Speech リソース名。custom_subdomain_name にも使うのでグローバルに一意（英小文字・数字・ハイフン 2〜64 文字）。削除後 48 時間は同じ名前で作れない"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$", var.account_name))
    error_message = "account_name は英小文字・数字・ハイフンの 2〜64 文字で、先頭と末尾はハイフン以外にする。"
  }
}

variable "location" {
  type        = string
  default     = "southeastasia"
  description = "Azure リージョン。日本語の HD 音声（DragonHD）は japaneast に無いので southeastasia を既定にする（変えると作り直しになる）"
}

variable "sku_name" {
  type        = string
  default     = "S0"
  description = "価格レベル。S0（従量課金）か F0（無料。fast / batch transcription が使えず、HD 音声の可否も未明記）"

  validation {
    condition     = contains(["S0", "F0"], var.sku_name)
    error_message = "sku_name は S0 か F0 にする。"
  }
}
