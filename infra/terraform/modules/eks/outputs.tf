output "cluster_name" { value = module.eks.cluster_name }
output "cluster_endpoint" { value = module.eks.cluster_endpoint }
output "cluster_ca" { value = module.eks.cluster_certificate_authority_data }
output "node_security_group_id" { value = module.eks.node_security_group_id }
output "oidc_provider_arn" { value = module.eks.oidc_provider_arn }
output "app_role_arn" { value = module.app_irsa.iam_role_arn }
output "lb_controller_role_arn" { value = module.lb_controller_irsa.iam_role_arn }
output "external_secrets_role_arn" { value = module.external_secrets_irsa.iam_role_arn }
