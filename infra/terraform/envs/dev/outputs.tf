output "irsa_role_arn" { value = module.stack.irsa_role_arn }
output "rds_endpoint" { value = module.stack.rds_endpoint }
output "cluster_name" { value = module.stack.cluster_name }
output "ecr_repository_url" { value = module.stack.ecr_repository_url }
output "ci_role_arn" { value = module.stack.ci_role_arn }
output "waf_acl_arn" { value = module.stack.waf_acl_arn }
output "app_secret_arn" { value = module.stack.app_secret_arn }
output "llm_secret_arn" { value = module.stack.llm_secret_arn }
