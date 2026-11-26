output "storage_account_name" {
  value = azurerm_storage_account.archive.name
}

output "container_name" {
  value = azurerm_storage_container.sessions.name
}

# `just env` / `just apply` が読んでローカル .env の空キーにだけ書く
output "primary_connection_string" {
  value     = azurerm_storage_account.archive.primary_connection_string
  sensitive = true
}
