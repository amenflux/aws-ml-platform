output "artifact_bucket" {
  value = aws_s3_bucket.artifacts.bucket
}

output "artifact_bucket_arn" {
  value = aws_s3_bucket.artifacts.arn
}

output "kms_key_arn" {
  value = aws_kms_key.ml.arn
}

output "sagemaker_execution_role_arn" {
  value = aws_iam_role.sagemaker_execution.arn
}

output "model_package_group_name" {
  value = aws_sagemaker_model_package_group.claims_triage.model_package_group_name
}

output "serving_baseline_s3_uri" {
  value = "s3://${aws_s3_bucket.artifacts.bucket}/${local.serving_baseline_key}"
}

output "serving_baseline_object_arn" {
  value = "${aws_s3_bucket.artifacts.arn}/${local.serving_baseline_key}"
}

output "guardrail_id" {
  value = aws_bedrock_guardrail.assistant.guardrail_id
}

output "guardrail_arn" {
  value = aws_bedrock_guardrail.assistant.guardrail_arn
}

output "guardrail_version" {
  value = aws_bedrock_guardrail_version.assistant.version
}
