# 費用の監視（無料）。この基盤のリソース（RepoPath タグ）の月額だけに対する通知で、止める機能は付けない
# （止まると依頼に気づけなくなる）。費用の上限は API の流量制限が受け持つ。

# RepoPath のコスト配分タグは aws-study が管理する。ここで aws_ce_cost_allocation_tag を作らない
resource "aws_budgets_budget" "monthly" {
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = format("%.2f", var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = ["user:RepoPath$AI-infra/agent-mailbox"]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }
}
