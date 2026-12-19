# 収集 API: Function URL → Lambda → DynamoDB。常時稼働のリソースは無い。費用の前提は README。

data "aws_caller_identity" "current" {}

locals {
  name          = "skill-tools-telemetry"
  ingest_name   = "${local.name}-ingest"
  stopper_name  = "${local.name}-stopper"
  function_name = { ingest = local.ingest_name, stopper = local.stopper_name }
  source_file   = { ingest = "handler.py", stopper = "stopper.py" }
}

resource "aws_dynamodb_table" "records" {
  name         = local.name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk" # <type>#<target>、カウンタは quota#<UTC の日付>
  range_key    = "sk" # <ISO 時刻>#<record id>

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  # FB は他に写しが無い
  lifecycle {
    prevent_destroy = true
  }
}

data "archive_file" "lambda" {
  for_each = local.source_file

  type             = "zip"
  source_file      = "${path.module}/../lambda/${each.value}"
  output_path      = "${path.module}/.terraform/${each.key}.zip"
  output_file_mode = "0644" # OS によって zip のハッシュが変わらないように固定する
}

# 自動作成に任せると保持が無期限になり、タグも付かない
resource "aws_cloudwatch_log_group" "lambda" {
  for_each = local.function_name

  name              = "/aws/lambda/${each.value}"
  retention_in_days = var.log_retention_days
}

data "aws_iam_policy_document" "assume_lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  for_each = local.function_name

  name               = each.value
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

data "aws_iam_policy_document" "ingest" {
  statement {
    sid       = "WriteRecords"
    actions   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.records.arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda["ingest"].arn}:*"]
  }
}

resource "aws_iam_role_policy" "ingest" {
  name   = "ingest"
  role   = aws_iam_role.lambda["ingest"].id
  policy = data.aws_iam_policy_document.ingest.json
}

resource "aws_lambda_function" "ingest" {
  function_name = local.ingest_name
  description   = "skill-tools telemetry ingest API"
  role          = aws_iam_role.lambda["ingest"].arn
  runtime       = "python3.14"
  architectures = ["arm64"]
  handler       = "handler.lambda_handler"
  memory_size   = 128
  timeout       = 5

  # 費用の上限。停止用 Lambda が 0 にした後は、次の apply でこの値に戻る
  reserved_concurrent_executions = var.reserved_concurrency

  filename         = data.archive_file.lambda["ingest"].output_path
  source_code_hash = data.archive_file.lambda["ingest"].output_base64sha256

  environment {
    variables = {
      TABLE_NAME        = aws_dynamodb_table.records.name
      INGEST_KEY        = var.ingest_key
      DAILY_WRITE_UNITS = tostring(var.daily_write_units)
      EVENT_TTL_DAYS    = tostring(var.event_ttl_days)
    }
  }

  # 既定のままだと呼び出しごとにシステムログが出て、取り込み費用が本体と同程度になる
  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
    log_group             = aws_cloudwatch_log_group.lambda["ingest"].name
  }

  # 作り直すと URL が変わり、配布済みクライアントの既定値が無効になる
  lifecycle {
    prevent_destroy = true
  }

  depends_on = [aws_iam_role_policy.ingest]
}

# 公開に要る権限（InvokeFunctionUrl と InvokeFunction）は provider が作成時に付けるので、aws_lambda_permission は書かない
resource "aws_lambda_function_url" "ingest" {
  function_name      = aws_lambda_function.ingest.function_name
  authorization_type = "NONE"

  lifecycle {
    prevent_destroy = true
  }
}
