output "url" {
  description = "Web UI と API の入口。端末の設定にはこれを書く"
  value       = "https://${aws_cloudfront_distribution.site.domain_name}"
}

output "table_name" {
  description = "依頼と端末を保存する DynamoDB テーブル"
  value       = aws_dynamodb_table.mailbox.name
}

output "user_pool_id" {
  description = "Web UI のユーザーを置く Cognito User Pool"
  value       = aws_cognito_user_pool.users.id
}

output "site_bucket" {
  description = "Web UI の静的ファイルを置くバケット"
  value       = aws_s3_bucket.site.id
}

output "login_url" {
  description = "Web UI のログイン（Cognito のマネージドログイン）。just web-deploy が config.json に書く"
  value       = local.login_url
}

output "client_id" {
  description = "Web UI のアプリクライアント ID（秘密ではない）。just web-deploy が config.json に書く"
  value       = aws_cognito_user_pool_client.web.id
}
