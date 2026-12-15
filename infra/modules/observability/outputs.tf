output "alerts_topic_arn" {
  value = aws_sns_topic.alerts.arn
}

output "application_log_group_name" {
  value = aws_cloudwatch_log_group.application.name
}

output "application_log_group_arn" {
  value = aws_cloudwatch_log_group.application.arn
}

output "kms_key_arn" {
  value = aws_kms_key.observability.arn
}
