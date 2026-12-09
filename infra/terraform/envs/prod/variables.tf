variable "region" {
  type    = string
  default = "us-east-1"
}
variable "github_repository" {
  type        = string
  description = "owner/repo that may deploy to this environment"
}
variable "eks_public_endpoint_cidrs" {
  type        = list(string)
  default     = []
  description = "Empty = private API endpoint only (deploy via VPN/runner in VPC)"
}
variable "alert_emails" {
  type    = list(string)
  default = []
}
