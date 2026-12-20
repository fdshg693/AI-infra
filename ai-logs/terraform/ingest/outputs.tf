# どちらも画面に出さない（バケット名はアカウント ID を含む）。使うスクリプトが `terraform output -raw` で読む

output "ingest_endpoint" {
  description = "OTLP のベース URL（末尾の / なし）。just ingest-apply が .env の INGEST_ENDPOINT に書く"
  value       = trimsuffix(aws_lambda_function_url.ingest.function_url, "/")
  sensitive   = true
}

output "logs_bucket" {
  description = "ログを保存する S3 バケット"
  value       = aws_s3_bucket.logs.id
  sensitive   = true
}
