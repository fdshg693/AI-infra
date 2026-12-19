# データと処理: DynamoDB と Lambda。常時稼働のリソースは無い。費用の前提は README。

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  name = "agent-mailbox"
}

# キーの意味は lambda/store.py の先頭の表
resource "aws_dynamodb_table" "mailbox" {
  name         = local.name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  dynamic "attribute" {
    for_each = toset(["pk", "sk", "index_pk", "index_sk"])
    content {
      name = attribute.value
      type = "S"
    }
  }

  # 本文は載せない（一覧は冒頭の preview で足り、読み書きの費用が減る）。1 つの索引に 20 個まで
  global_secondary_index {
    name            = "lookup"
    projection_type = "INCLUDE"
    key_schema {
      attribute_name = "index_pk"
      key_type       = "HASH"
    }
    key_schema {
      attribute_name = "index_sk"
      key_type       = "RANGE"
    }
    non_key_attributes = [
      "id",
      "title",
      "preview",
      "target",
      "sender",
      "status",
      "claimer",
      "version",
      "message_count",
      "created_at",
      "updated_at",
      "closed_at",
      "expires_at",
      "request_id",
      "message_id",
      "repo",
      "exclude_branch",
      "kind",
      "author",
    ]
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  deletion_protection_enabled = true

  # 依頼と端末の登録は他に写しが無い
  lifecycle {
    prevent_destroy = true
  }
}

data "archive_file" "api" {
  type             = "zip"
  source_dir       = "${path.module}/../lambda"
  excludes         = ["__pycache__/**"]
  output_path      = "${path.module}/.terraform/api.zip"
  output_file_mode = "0644" # OS によって zip のハッシュが変わらないように固定する
}

# 自動作成に任せると保持が無期限になり、タグも付かない
resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${local.name}-api"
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

resource "aws_iam_role" "api" {
  name               = "${local.name}-api"
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

data "aws_iam_policy_document" "api" {
  statement {
    sid = "UseTable"
    actions = [
      "dynamodb:BatchGetItem",
      "dynamodb:DeleteItem",
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:Query",
      "dynamodb:UpdateItem",
    ]
    resources = [aws_dynamodb_table.mailbox.arn, "${aws_dynamodb_table.mailbox.arn}/index/lookup"]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.api.arn}:*"]
  }
}

resource "aws_iam_role_policy" "api" {
  name   = "api"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api.json
}

resource "aws_lambda_function" "api" {
  function_name = "${local.name}-api"
  description   = "agent-mailbox API"
  role          = aws_iam_role.api.arn
  runtime       = "python3.14"
  architectures = ["arm64"]
  handler       = "handler.lambda_handler"
  memory_size   = 256
  timeout       = 10

  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256

  environment {
    variables = {
      TABLE_NAME = aws_dynamodb_table.mailbox.name
    }
  }

  # 既定のままだと呼び出しごとにシステムログが出る
  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
    log_group             = aws_cloudwatch_log_group.api.name
  }

  depends_on = [aws_iam_role_policy.api]
}
