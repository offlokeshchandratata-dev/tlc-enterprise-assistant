output "bootstrap_brokers_sasl_scram" { value = aws_msk_cluster.this.bootstrap_brokers_sasl_scram }
output "cluster_arn" { value = aws_msk_cluster.this.arn }
output "cluster_name" { value = aws_msk_cluster.this.cluster_name }
output "scram_username" { value = "genai-app" }
output "scram_password" {
  value     = random_password.scram.result
  sensitive = true
}
