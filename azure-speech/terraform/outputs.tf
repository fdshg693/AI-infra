# キー（primary_access_key）は出力しない。CLI への設定は `just set-cli-key` が az CLI から直接書き込む。

output "resource_group_name" {
  value = azurerm_resource_group.speech.name
}

output "account_name" {
  value = azurerm_cognitive_account.speech.name
}

output "region" {
  value = azurerm_cognitive_account.speech.location
}

output "endpoint" {
  value = azurerm_cognitive_account.speech.endpoint
}

output "sku_name" {
  value = azurerm_cognitive_account.speech.sku_name
}
