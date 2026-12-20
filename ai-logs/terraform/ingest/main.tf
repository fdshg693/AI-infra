# OTLP ログの受け口: Function URL → 受信 Lambda → S3。常時稼働のリソースは無い。
# VM 用の terraform/ とは state が別で、`just tf-destroy` はここに触れない。

data "aws_caller_identity" "current" {}

locals {
  name          = "ai-logs"
  ingest_name   = "${local.name}-ingest"
  stopper_name  = "${local.name}-stopper"
  function_name = { ingest = local.ingest_name, stopper = local.stopper_name }
  source_file   = { ingest = "handler.py", stopper = "stopper.py" }
}

# ログにはメールアドレスと組織 ID が載る。小さなオブジェクトが多く低頻度アクセス層は割高なので、S3 標準のまま期限も付けない
resource "aws_s3_bucket" "logs" {
  bucket = "${local.name}-${data.aws_caller_identity.current.account_id}-ap-northeast-1"

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "logs" {
  bucket = aws_s3_bucket.logs.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "logs" {
  bucket = aws_s3_bucket.logs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.logs.arn, "${aws_s3_bucket.logs.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "logs" {
  bucket = aws_s3_bucket.logs.id
  policy = data.aws_iam_policy_document.bucket.json

  depends_on = [aws_s3_bucket_public_access_block.logs]
}

data "archive_file" "lambda" {
  for_each = local.source_file

  type             = "zip"
  source_file      = "${path.module}/../../lambda/${each.value}"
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

# 書くだけ。受け口が破られても、保存済みのログは読まれず、消されない
data "aws_iam_policy_document" "ingest" {
  statement {
    sid       = "WriteOtlp"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.logs.arn}/otlp/*"]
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
  description   = "ai-logs OTLP log receiver"
  role          = aws_iam_role.lambda["ingest"].arn
  runtime       = "python3.14"
  architectures = ["arm64"]
  handler       = "handler.lambda_handler"
  memory_size   = 128
  timeout       = 15

  # 費用の上限。停止用 Lambda が 0 にした後は、次の apply でこの値に戻る
  reserved_concurrent_executions = var.reserved_concurrency

  filename         = data.archive_file.lambda["ingest"].output_path
  source_code_hash = data.archive_file.lambda["ingest"].output_base64sha256

  environment {
    variables = {
      BUCKET_NAME   = aws_s3_bucket.logs.id
      TOKEN_SHA256S = join(",", var.token_sha256s)
    }
  }

  # 既定のままだと呼び出しごとにシステムログが出て、取り込み費用が本体と同程度になる
  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
    log_group             = aws_cloudwatch_log_group.lambda["ingest"].name
  }

  # 作り直すと URL が変わり、全端末の送信設定がやり直しになる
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
