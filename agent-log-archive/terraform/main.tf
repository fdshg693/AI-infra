# ローカル AI ログの正規化 NDJSON を置く Azure Blob（Hot / LRS）。
# ai-logs のアーカイブ（Cool、日次 1 ファイル）とはリソースを共有しない。

locals {
  tags = {
    application = "agent-log-archive"
    managedBy   = "terraform"
  }
}

resource "azurerm_resource_group" "archive" {
  name     = var.resource_group_name
  location = var.location
  tags     = local.tags
}

resource "azurerm_storage_account" "archive" {
  name                     = var.storage_account_name
  resource_group_name      = azurerm_resource_group.archive.name
  location                 = azurerm_resource_group.archive.location
  account_tier             = "Standard"
  account_replication_type = "LRS"
  account_kind             = "StorageV2"
  access_tier              = "Hot"
  min_tls_version          = "TLS1_2"
  # コンテナの匿名アクセスをアカウント側でも拒否する
  allow_nested_items_to_be_public = false
  https_traffic_only_enabled      = true
  tags                            = local.tags

  lifecycle {
    # 作り直すと Blob（過去のログ）が消える
    prevent_destroy = true
  }
}

resource "azurerm_storage_container" "sessions" {
  name                  = var.container_name
  storage_account_id    = azurerm_storage_account.archive.id
  container_access_type = "private"

  lifecycle {
    prevent_destroy = true
  }
}
