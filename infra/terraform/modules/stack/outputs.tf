# Consumed by the CD pipeline to render infra/kubernetes/overlays/<env>/outputs.env
output "irsa_role_arn" { value = module.eks.app_role_arn }
output "rds_endpoint" { value = module.data.db_endpoint }
output "cluster_name" { value = module.eks.cluster_name }
output "cluster_endpoint" { value = module.eks.cluster_endpoint }
output "cluster_ca" { value = module.eks.cluster_ca }
output "ecr_repository_url" { value = module.platform.ecr_repository_url }
output "ci_role_arn" { value = module.platform.ci_role_arn }
output "waf_acl_arn" { value = module.platform.waf_acl_arn }
output "app_secret_arn" { value = module.platform.app_secret_arn }
output "llm_secret_arn" { value = module.platform.llm_secret_arn }
output "db_master_secret_arn" { value = module.data.db_master_secret_arn }
output "prometheus_workspace_endpoint" { value = module.platform.prometheus_workspace_endpoint }
