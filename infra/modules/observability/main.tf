data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
}

# -----------------------------------------------------------------------------
# Alert routing. CloudWatch alarms on AWS-managed services (Bedrock,
# SageMaker) and on the drift metric publish here; in-cluster alerts go
# through Alertmanager. The key policy has to let CloudWatch publish — the
# AWS-managed SNS key does not, which silently drops every alarm.
# -----------------------------------------------------------------------------

data "aws_iam_policy_document" "alerts_key" {
  statement {
    sid       = "AccountAdministration"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }

  statement {
    sid       = "CloudWatchAlarmsPublish"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
  }

  statement {
    sid       = "CloudWatchLogs"
    actions   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["logs.${local.region}.amazonaws.com"]
    }

    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:*"]
    }
  }
}

resource "aws_kms_key" "observability" {
  description             = "Encrypts the alert topic and application logs"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.alerts_key.json
  tags                    = var.tags
}

resource "aws_kms_alias" "observability" {
  name          = "alias/${var.name}-observability"
  target_key_id = aws_kms_key.observability.key_id
}

resource "aws_sns_topic" "alerts" {
  name              = "${var.name}-alerts"
  kms_master_key_id = aws_kms_key.observability.arn
  tags              = var.tags
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# -----------------------------------------------------------------------------
# Application logs. The CloudWatch Observability add-on writes container logs
# here; creating the group first means retention and encryption are set by us
# instead of "never expire, AWS-managed key".
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "application" {
  name              = "/aws/containerinsights/${var.cluster_name}/application"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.observability.arn
  tags              = var.tags
}

# -----------------------------------------------------------------------------
# Model health: drift
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "feature_drift" {
  alarm_name        = "${var.name}-claims-feature-drift"
  alarm_description = "At least one input feature has shifted significantly from the training baseline. Runbook: docs/runbooks/claims-drift.md"

  namespace   = var.drift_metric_namespace
  metric_name = "MaxFeatureDriftPSI"
  statistic   = "Maximum"
  # The job runs once a day over the previous 24 hours.
  period = 86400

  comparison_operator = "GreaterThanThreshold"
  threshold           = var.drift_psi_threshold
  evaluation_periods  = 1
  # No data means the job did not run or saw too few claims; that has its own
  # alarm below and must not read as "no drift".
  treat_missing_data = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}

# Dead man's switch: a drift monitor that has silently stopped is worse than
# none, because the dashboard still looks green.
resource "aws_cloudwatch_metric_alarm" "drift_job_silent" {
  alarm_name        = "${var.name}-claims-drift-job-silent"
  alarm_description = "The drift job has not reported for a day. Check the CronJob in the inference namespace. Runbook: docs/runbooks/claims-drift.md"

  namespace   = var.drift_metric_namespace
  metric_name = "SampleCount"
  statistic   = "SampleCount"
  period      = 86400

  comparison_operator = "LessThanThreshold"
  threshold           = 1
  evaluation_periods  = 1
  treat_missing_data  = "breaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}

# -----------------------------------------------------------------------------
# Serving health: the SageMaker endpoint
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "endpoint_errors" {
  alarm_name        = "${var.name}-claims-endpoint-5xx"
  alarm_description = "The claims-triage endpoint is returning server errors. Runbook: docs/runbooks/claims-endpoint.md"

  namespace   = "AWS/SageMaker"
  metric_name = "Invocation5XXErrors"
  statistic   = "Sum"
  period      = 300
  dimensions = {
    EndpointName = var.claims_endpoint_name
    VariantName  = "AllTraffic"
  }

  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  # Two of three five-minute periods: one blip during a cold start should not
  # page anyone.
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}

resource "aws_cloudwatch_metric_alarm" "endpoint_latency" {
  alarm_name        = "${var.name}-claims-endpoint-latency"
  alarm_description = "p95 model latency above one second. Runbook: docs/runbooks/claims-endpoint.md"

  namespace          = "AWS/SageMaker"
  metric_name        = "ModelLatency"
  extended_statistic = "p95"
  period             = 300
  dimensions = {
    EndpointName = var.claims_endpoint_name
    VariantName  = "AllTraffic"
  }

  comparison_operator = "GreaterThanThreshold"
  # ModelLatency is reported in microseconds.
  threshold           = 1000000
  evaluation_periods  = 3
  datapoints_to_alarm = 3
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}

# -----------------------------------------------------------------------------
# Generative AI health: Bedrock throttling means the account's on-demand
# quota is the bottleneck, which no amount of pod scaling will fix.
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "bedrock_throttling" {
  alarm_name        = "${var.name}-bedrock-throttling"
  alarm_description = "Bedrock is throttling model invocations. Runbook: docs/runbooks/bedrock-throttling.md"

  namespace   = "AWS/Bedrock"
  metric_name = "InvocationThrottles"
  statistic   = "Sum"
  period      = 300
  dimensions = {
    ModelId = var.bedrock_model_id
  }

  comparison_operator = "GreaterThanThreshold"
  threshold           = 5
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
  tags          = var.tags
}
