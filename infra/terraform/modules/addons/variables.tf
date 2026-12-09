variable "cluster_name" { type = string }
variable "region" { type = string }
variable "vpc_id" { type = string }
variable "oidc_provider_arn" { type = string }
variable "lb_controller_role_arn" { type = string }
variable "external_secrets_role_arn" { type = string }
variable "tags" { type = map(string) }
