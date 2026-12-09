output "kms_key_arn" { value = aws_kms_key.data.arn }
output "documents_bucket_arn" { value = aws_s3_bucket.documents.arn }
output "documents_bucket" { value = aws_s3_bucket.documents.id }
