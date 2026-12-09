# One environment of the platform. envs/<env> only chooses sizes.

data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

locals {
  name          = "genai-assistant-${var.environment}"
  app_namespace = "genai-${var.environment}"
  secret_prefix = "genai-assistant/${var.environment}"
  tags = merge(var.tags, {
    Project     = "enterprise-genai-assistant"
    Environment = var.environment
    ManagedBy   = "terraform"
  })
}

module "network" {
  source             = "../network"
  name               = local.name
  cidr               = var.vpc_cidr
  azs                = var.azs
  single_nat_gateway = var.environment == "dev"
  tags               = local.tags
}

module "storage" {
  source              = "../storage"
  name                = local.name
  deletion_protection = var.deletion_protection
  tags                = local.tags
}

module "eks" {
  source                = "../eks"
  name                  = local.name
  kubernetes_version    = var.kubernetes_version
  vpc_id                = module.network.vpc_id
  private_subnets       = module.network.private_subnets
  public_endpoint       = var.eks_public_endpoint
  public_endpoint_cidrs = var.eks_public_endpoint_cidrs
  node_instance_types   = var.node_instance_types
  node_capacity_type    = var.node_capacity_type
  node_min              = var.node_min
  node_max              = var.node_max
  app_namespace         = local.app_namespace
  documents_bucket_arn  = module.storage.documents_bucket_arn
  kms_key_arn           = module.storage.kms_key_arn
  secret_arn_patterns = [
    "arn:aws:secretsmanager:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:secret:${local.secret_prefix}/*"
  ]
  tags = local.tags
}

module "data" {
  source                = "../data"
  name                  = local.name
  vpc_id                = module.network.vpc_id
  database_subnets      = module.network.database_subnets
  database_subnet_group = module.network.database_subnet_group
  app_security_group_id = module.eks.node_security_group_id
  kms_key_arn           = module.storage.kms_key_arn
  db_instance_class     = var.db_instance_class
  db_storage_gb         = var.db_storage_gb
  db_multi_az           = var.db_multi_az
  db_backup_days        = var.db_backup_days
  redis_node_type       = var.redis_node_type
  redis_replicas        = var.redis_replicas
  deletion_protection   = var.deletion_protection
  tags                  = local.tags
}

module "messaging" {
  source                = "../messaging"
  name                  = local.name
  vpc_id                = module.network.vpc_id
  subnets               = module.network.database_subnets
  app_security_group_id = module.eks.node_security_group_id
  kms_key_arn           = module.storage.kms_key_arn
  kafka_version         = "3.6.0"
  broker_count          = var.kafka_brokers
  broker_instance_type  = var.kafka_instance_type
  broker_storage_gb     = var.kafka_storage_gb
  tags                  = local.tags
}

module "platform" {
  source                      = "../platform"
  name                        = local.name
  environment                 = var.environment
  app_namespace               = local.app_namespace
  ecr_repository              = "genai-assistant"
  secret_prefix               = local.secret_prefix
  kms_key_arn                 = module.storage.kms_key_arn
  redis_endpoint              = module.data.redis_endpoint
  redis_auth_token            = module.data.redis_auth_token
  kafka_bootstrap             = module.messaging.bootstrap_brokers_sasl_scram
  kafka_username              = module.messaging.scram_username
  kafka_password              = module.messaging.scram_password
  waf_rate_limit_per_5m       = var.waf_rate_limit_per_5m
  github_repository           = var.github_repository
  create_github_oidc_provider = var.create_github_oidc_provider
  eks_cluster_name            = module.eks.cluster_name
  eks_cluster_arn             = "arn:aws:eks:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:cluster/${module.eks.cluster_name}"
  db_instance_id              = module.data.db_instance_id
  redis_group_id              = module.data.redis_group_id
  msk_cluster_name            = module.messaging.cluster_name
  alert_emails                = var.alert_emails
  deletion_protection         = var.deletion_protection
  tags                        = local.tags
}

module "addons" {
  source                    = "../addons"
  cluster_name              = module.eks.cluster_name
  region                    = data.aws_region.current.name
  vpc_id                    = module.network.vpc_id
  oidc_provider_arn         = module.eks.oidc_provider_arn
  lb_controller_role_arn    = module.eks.lb_controller_role_arn
  external_secrets_role_arn = module.eks.external_secrets_role_arn
  tags                      = local.tags
}
