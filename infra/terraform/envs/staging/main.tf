terraform {
  required_version = ">= 1.6"
  # Partial config: `terraform init -backend-config=backend.hcl`
  # (S3 state, encrypted with KMS, DynamoDB lock table).
  backend "s3" {}
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 2.15"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "enterprise-genai-assistant", Environment = "staging" }
  }
}

provider "helm" {
  kubernetes {
    host                   = module.stack.cluster_endpoint
    cluster_ca_certificate = base64decode(module.stack.cluster_ca)
    exec {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = ["eks", "get-token", "--cluster-name", module.stack.cluster_name, "--region", var.region]
    }
  }
}

module "stack" {
  source = "../../modules/stack"

  environment               = "staging"
  vpc_cidr                  = "10.20.0.0/16"
  azs                       = ["${var.region}a", "${var.region}b", "${var.region}c"]
  eks_public_endpoint       = length(var.eks_public_endpoint_cidrs) > 0
  eks_public_endpoint_cidrs = var.eks_public_endpoint_cidrs
  node_instance_types       = ["m6i.large"]
  node_capacity_type        = "ON_DEMAND"
  node_min                  = 2
  node_max                  = 6
  db_instance_class         = "db.r6g.large"
  db_storage_gb             = 50
  db_multi_az               = false
  db_backup_days            = 7
  redis_node_type           = "cache.r7g.large"
  redis_replicas            = 1
  kafka_brokers             = 3
  kafka_instance_type       = "kafka.m5.large"
  kafka_storage_gb          = 100
  github_repository         = var.github_repository
  create_github_oidc_provider = false
  alert_emails              = var.alert_emails
  deletion_protection       = true
}
