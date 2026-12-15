output "region" {
  value = var.region
}

output "cluster_name" {
  value = module.eks.cluster_name
}

output "ecr_repositories" {
  value = { for name, repository in aws_ecr_repository.this : name => repository.repository_url }
}

output "artifact_bucket" {
  value = module.ml.artifact_bucket
}

output "sagemaker_execution_role_arn" {
  value = module.ml.sagemaker_execution_role_arn
}

output "guardrail_id" {
  value = module.ml.guardrail_id
}

output "guardrail_version" {
  value = module.ml.guardrail_version
}

output "application_log_group" {
  value = module.observability.application_log_group_name
}

output "alerts_topic_arn" {
  value = module.observability.alerts_topic_arn
}

output "deploy_configuration_parameters" {
  description = "SSM parameters the workflows read their configuration from"
  value       = { for key, parameter in aws_ssm_parameter.deploy : key => parameter.name }
}

output "github_deploy_role_arn" {
  description = "Set as the AWS_DEPLOY_ROLE_ARN variable on the dev environment"
  value       = aws_iam_role.github_deploy.arn
}

output "vpc_id" {
  value = module.network.vpc_id
}

output "secret_names" {
  description = "Secrets Manager secrets to fill once with scripts/set-secret.sh"
  value       = { for key, secret in aws_secretsmanager_secret.this : key => secret.name }
}
