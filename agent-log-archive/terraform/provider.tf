terraform {
  required_providers {
    azurerm = {
      source = "hashicorp/azurerm"
      # ai-logs の archive と同じ制約。2026-11 時点の 5.14 系。
      version = "~> 5.14"
    }
  }
}

# 認証は az CLI（`az login` 済みであること。use_cli の既定 true）。
provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
  # v5 の既定と同じだが明示する。Microsoft.Storage はサブスクリプションで登録済み。
  resource_provider_registrations = "none"
}
