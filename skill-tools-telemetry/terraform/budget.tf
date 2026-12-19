# 月額予算と自動停止: Budgets（実績 100%）→ SNS → 停止用 Lambda が収集 Lambda の予約同時実行を 0 にする。
# Budgets の更新は 1 日最大 3 回なので、即時の上限は予約同時実行と 1 日の書き込み上限が受け持つ。

# 通知に秘密は無いので暗号化しない（KMS キーの費用と権限が増えるだけ）
resource "aws_sns_topic" "budget" {
  name = "${local.name}-budget"
}

data "aws_iam_policy_document" "budget_topic" {
  statement {
    sid       = "AllowBudgets"
    actions   = ["SNS:Publish"]
    resources = [aws_sns_topic.budget.arn]
    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "budget" {
  arn    = aws_sns_topic.budget.arn
  policy = data.aws_iam_policy_document.budget_topic.json
}

# RepoPath のコスト配分タグは aws-study が管理する。ここで aws_ce_cost_allocation_tag を作らない
resource "aws_budgets_budget" "monthly" {
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = format("%.2f", var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = ["user:RepoPath$AI-infra/skill-tools-telemetry"]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
    subscriber_sns_topic_arns  = [aws_sns_topic.budget.arn]
  }

  depends_on = [aws_sns_topic_policy.budget]
}

data "aws_iam_policy_document" "stopper" {
  statement {
    sid       = "StopIngest"
    actions   = ["lambda:PutFunctionConcurrency"]
    resources = [aws_lambda_function.ingest.arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda["stopper"].arn}:*"]
  }
}

resource "aws_iam_role_policy" "stopper" {
  name   = "stopper"
  role   = aws_iam_role.lambda["stopper"].id
  policy = data.aws_iam_policy_document.stopper.json
}

resource "aws_lambda_function" "stopper" {
  function_name = local.stopper_name
  description   = "Stops the skill-tools telemetry ingest function when its budget is exceeded"
  role          = aws_iam_role.lambda["stopper"].arn
  runtime       = "python3.14"
  architectures = ["arm64"]
  handler       = "stopper.lambda_handler"
  memory_size   = 128
  timeout       = 30

  filename         = data.archive_file.lambda["stopper"].output_path
  source_code_hash = data.archive_file.lambda["stopper"].output_base64sha256

  environment {
    variables = {
      INGEST_FUNCTION_NAME = aws_lambda_function.ingest.function_name
    }
  }

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
    log_group             = aws_cloudwatch_log_group.lambda["stopper"].name
  }

  depends_on = [aws_iam_role_policy.stopper]
}

resource "aws_lambda_permission" "budget_topic" {
  statement_id  = "AllowBudgetTopic"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.stopper.function_name
  principal     = "sns.amazonaws.com"
  source_arn    = aws_sns_topic.budget.arn
}

resource "aws_sns_topic_subscription" "stopper" {
  topic_arn = aws_sns_topic.budget.arn
  protocol  = "lambda"
  endpoint  = aws_lambda_function.stopper.arn

  depends_on = [aws_lambda_permission.budget_topic]
}
