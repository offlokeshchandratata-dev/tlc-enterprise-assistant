output "db_endpoint" { value = aws_db_instance.pg.address }
output "db_master_secret_arn" { value = aws_db_instance.pg.master_user_secret[0].secret_arn }
output "db_instance_id" { value = aws_db_instance.pg.identifier }
output "redis_endpoint" { value = aws_elasticache_replication_group.redis.primary_endpoint_address }
output "redis_group_id" { value = aws_elasticache_replication_group.redis.id }
output "redis_auth_token" {
  value     = random_password.redis_auth.result
  sensitive = true
}
