variable "name" { type = string }
variable "environment" { type = string }
variable "app_namespace" { type = string }
variable "ecr_repository" { type = string }
variable "secret_prefix" { type = string }
variable "kms_key_arn" { type = string }
variable "redis_endpoint" { type = string }
variable "redis_auth_token" {
  type      = string
  sensitive = true
}
variable "kafka_bootstrap" { type = string }
variable "kafka_username" { type = string }
variable "kafka_password" {
  type      = string
  sensitive = true
}
variable "waf_rate_limit_per_5m" { type = number }
variable "github_repository" {
  type        = string
  description = "owner/repo allowed to deploy via OIDC"
}
variable "create_github_oidc_provider" {
  type        = bool
  description = "The GitHub OIDC provider is account-wide: create it in one environment only"
}
variable "eks_cluster_name" { type = string }
variable "eks_cluster_arn" { type = string }
variable "db_instance_id" { type = string }
variable "redis_group_id" { type = string }
variable "msk_cluster_name" { type = string }
variable "alert_emails" { type = list(string) }
variable "deletion_protection" { type = bool }
variable "tags" { type = map(string) }
