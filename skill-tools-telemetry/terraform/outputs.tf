output "ingest_url" {
  description = "収集 API の URL（skill-tools の telemetry.endpoint の既定値）"
  value       = "${aws_lambda_function_url.ingest.function_url}v1/ingest"
}

output "table_name" {
  description = "レコードを保存する DynamoDB テーブル"
  value       = aws_dynamodb_table.records.name
}
