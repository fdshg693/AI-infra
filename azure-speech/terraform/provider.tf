terraform {
  required_providers {
    azurerm = {
      source = "hashicorp/azurerm"
      # infra/ai-logs/terraform/archive と揃える（2026-11 時点の最新は 5.14 系）
      version = "~> 5.14"
    }
  }
}

# 認証は az CLI（`az login` 済みであること。use_cli の既定 true）。
provider "azurerm" {
  features {
    cognitive_account {
      # 既定値だが明示する。destroy で soft delete のまま残さず purge まで行い、同じ名前ですぐ作り直せるようにする
      purge_soft_delete_on_destroy = true
    }
  }
  subscription_id = var.subscription_id
  # Microsoft.CognitiveServices が未登録のサブスクリプションでは、この provider の apply 前に
  # `az provider register --namespace Microsoft.CognitiveServices` を一度実行する（README 参照）
  resource_provider_registrations = "none"
}
