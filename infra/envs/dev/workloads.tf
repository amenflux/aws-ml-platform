# -----------------------------------------------------------------------------
# Workload identities. Each Kubernetes service account maps to exactly one IAM
# role with exactly the permissions that workload needs. Pod Identity binds
# them on the AWS side, so the Helm chart carries no role ARNs.
# -----------------------------------------------------------------------------

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id    = data.aws_caller_identity.current.account_id
  partition     = data.aws_partition.current.partition
  sagemaker_arn = "arn:${local.partition}:sagemaker:${var.region}:${local.account_id}"
}

module "inference_api_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                 = "${local.name}-inference-api"
  attach_custom_policy = true

  policy_statements = [
    {
      sid     = "InvokeModels"
      actions = ["bedrock:InvokeModel"]
      # A cross-region inference profile routes to the foundation model in
      # any EU region, so both the profile and the model in every region
      # must be allowed.
      resources = [
        "arn:${local.partition}:bedrock:${var.region}:${local.account_id}:inference-profile/${var.chat_model_id}",
        "arn:${local.partition}:bedrock:*::foundation-model/${trimprefix(var.chat_model_id, "eu.")}",
        "arn:${local.partition}:bedrock:${var.region}::foundation-model/${var.embedding_model_id}",
      ]
    },
    {
      sid       = "ApplyGuardrail"
      actions   = ["bedrock:ApplyGuardrail"]
      resources = [module.ml.guardrail_arn]
    },
    {
      sid       = "ScoreClaims"
      actions   = ["sagemaker:InvokeEndpoint"]
      resources = ["${local.sagemaker_arn}:endpoint/${local.claims_model}"]
    },
  ]

  associations = {
    inference_api = {
      cluster_name    = module.eks.cluster_name
      namespace       = local.namespaces.inference
      service_account = local.service_accounts.inference_api
    }
  }
}

module "drift_job_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                 = "${local.name}-claims-drift-job"
  attach_custom_policy = true

  policy_statements = [
    {
      sid       = "QueryInferenceLog"
      actions   = ["logs:StartQuery"]
      resources = ["${module.observability.application_log_group_arn}:*", module.observability.application_log_group_arn]
    },
    {
      # Query results are addressed by query ID, which has no ARN.
      sid       = "ReadQueryResults"
      actions   = ["logs:GetQueryResults", "logs:StopQuery"]
      resources = ["*"]
    },
    {
      sid       = "ReadServingBaseline"
      actions   = ["s3:GetObject"]
      resources = [module.ml.serving_baseline_object_arn]
    },
    {
      sid       = "DecryptServingBaseline"
      actions   = ["kms:Decrypt"]
      resources = [module.ml.kms_key_arn]
    },
    {
      sid       = "PublishDriftMetrics"
      actions   = ["cloudwatch:PutMetricData"]
      resources = ["*"]
      condition = [{
        test     = "StringEquals"
        variable = "cloudwatch:namespace"
        values   = [local.drift_metric_namespace]
      }]
    },
  ]

  associations = {
    drift_job = {
      cluster_name    = module.eks.cluster_name
      namespace       = local.namespaces.inference
      service_account = local.service_accounts.drift_job
    }
  }
}

# Grafana reads CloudWatch directly for the metrics only AWS has: Bedrock
# invocations and throttles, SageMaker endpoint latency, the drift PSI.
module "grafana_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name = "${local.name}-grafana"

  additional_policy_arns = {
    cloudwatch_read_only = "arn:${local.partition}:iam::aws:policy/CloudWatchReadOnlyAccess"
  }

  associations = {
    grafana = {
      cluster_name    = module.eks.cluster_name
      namespace       = local.namespaces.monitoring
      service_account = local.service_accounts.grafana
    }
  }
}

# Alertmanager publishes cluster alerts to the same SNS topic as the
# CloudWatch alarms: one place to subscribe, one on-call route.
module "alertmanager_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                 = "${local.name}-alertmanager"
  attach_custom_policy = true

  policy_statements = [
    {
      sid       = "PublishAlerts"
      actions   = ["sns:Publish"]
      resources = [module.observability.alerts_topic_arn]
    },
    {
      # The topic is encrypted with the platform's observability key.
      sid       = "EncryptAlerts"
      actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
      resources = [module.observability.kms_key_arn]
    },
  ]

  associations = {
    alertmanager = {
      cluster_name    = module.eks.cluster_name
      namespace       = local.namespaces.monitoring
      service_account = local.service_accounts.alertmanager
    }
  }
}

# External Secrets copies the platform's secrets from Secrets Manager into
# Kubernetes Secrets. It can read those secrets and nothing else; the pods that
# consume them need no AWS access for it.
module "external_secrets_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                 = "${local.name}-external-secrets"
  attach_custom_policy = true

  policy_statements = [
    {
      sid       = "ReadPlatformSecrets"
      actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      resources = [for secret in aws_secretsmanager_secret.this : secret.arn]
    },
    {
      sid       = "DecryptPlatformSecrets"
      actions   = ["kms:Decrypt"]
      resources = [aws_kms_key.secrets.arn]
    },
  ]

  associations = {
    external_secrets = {
      cluster_name    = module.eks.cluster_name
      namespace       = local.namespaces.external_secrets
      service_account = local.service_accounts.external_secrets
    }
  }
}
