output "ecr_repository_url" { value = aws_ecr_repository.app.repository_url }
output "app_secret_arn" { value = aws_secretsmanager_secret.app.arn }
output "llm_secret_arn" { value = aws_secretsmanager_secret.llm.arn }
output "waf_acl_arn" { value = aws_wafv2_web_acl.api.arn }
output "ci_role_arn" { value = aws_iam_role.ci.arn }
output "prometheus_workspace_endpoint" { value = aws_prometheus_workspace.this.prometheus_endpoint }
output "alerts_topic_arn" { value = aws_sns_topic.alerts.arn }
