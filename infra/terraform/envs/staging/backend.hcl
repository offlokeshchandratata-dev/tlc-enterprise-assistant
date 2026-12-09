# Create once per AWS account (bootstrap): S3 bucket with versioning + KMS, DynamoDB table.
bucket         = "genai-assistant-terraform-state"
key            = "staging/terraform.tfstate"
region         = "us-east-1"
encrypt        = true
dynamodb_table = "genai-assistant-terraform-locks"
