variable "environment" {
  type = string
  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging or prod"
  }
}
variable "vpc_cidr" { type = string }
variable "azs" { type = list(string) }
variable "kubernetes_version" {
  type    = string
  default = "1.30"
}
variable "eks_public_endpoint" { type = bool }
variable "eks_public_endpoint_cidrs" {
  type    = list(string)
  default = []
}
variable "node_instance_types" { type = list(string) }
variable "node_capacity_type" { type = string }
variable "node_min" { type = number }
variable "node_max" { type = number }
variable "db_instance_class" { type = string }
variable "db_storage_gb" { type = number }
variable "db_multi_az" { type = bool }
variable "db_backup_days" { type = number }
variable "redis_node_type" { type = string }
variable "redis_replicas" { type = number }
variable "kafka_brokers" { type = number }
variable "kafka_instance_type" { type = string }
variable "kafka_storage_gb" { type = number }
variable "waf_rate_limit_per_5m" {
  type    = number
  default = 2000
}
variable "github_repository" { type = string }
variable "create_github_oidc_provider" { type = bool }
variable "alert_emails" {
  type    = list(string)
  default = []
}
variable "deletion_protection" { type = bool }
variable "tags" {
  type    = map(string)
  default = {}
}
