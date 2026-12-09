variable "name" { type = string }
variable "kubernetes_version" { type = string }
variable "vpc_id" { type = string }
variable "private_subnets" { type = list(string) }
variable "public_endpoint" { type = bool }
variable "public_endpoint_cidrs" { type = list(string) }
variable "node_instance_types" { type = list(string) }
variable "node_capacity_type" { type = string }
variable "node_min" { type = number }
variable "node_max" { type = number }
variable "app_namespace" { type = string }
variable "documents_bucket_arn" { type = string }
variable "kms_key_arn" { type = string }
variable "secret_arn_patterns" {
  type        = list(string)
  description = "Secrets Manager ARNs (wildcards allowed) External Secrets may read"
}
variable "tags" { type = map(string) }
