# azspeech CLI（tools/azspeech）が使う Azure AI Speech リソース。
# TTS と、将来の STT（fast transcription・話者分離）で同じリソース・同じキーを共有する。

locals {
  tags = {
    application = "azspeech"
    managedBy   = "terraform"
  }
}

resource "azurerm_resource_group" "speech" {
  name     = var.resource_group_name
  location = var.location
  tags     = local.tags
}

resource "azurerm_cognitive_account" "speech" {
  name                = var.account_name
  resource_group_name = azurerm_resource_group.speech.name
  location            = azurerm_resource_group.speech.location
  kind                = "SpeechServices"
  sku_name            = var.sku_name

  # 後から付けると作り直しになる。Entra ID 認証・STS トークン・fast transcription のエンドポイント
  # （https://{name}.cognitiveservices.azure.com）に要るので最初から付ける
  custom_subdomain_name = var.account_name

  # CLI はキー（Ocp-Apim-Subscription-Key）で呼ぶので、キー認証は有効のまま（既定値だが明示する）
  local_auth_enabled = true

  tags = local.tags
}
