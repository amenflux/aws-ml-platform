data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
  sagemaker  = "arn:${local.partition}:sagemaker:${local.region}:${local.account_id}"

  # Where the drift job reads the baseline of the model currently serving.
  # Written by promotion, read by the drift job; both get it from here.
  serving_baseline_key = "${var.model_package_group_name}/serving/baseline.json"
}

# -----------------------------------------------------------------------------
# Artifact store: training data, model artifacts, evaluation reports and the
# drift baseline. Encrypted with a key this platform controls, so access can
# be revoked or audited independently of S3 permissions.
# -----------------------------------------------------------------------------

# CloudWatch Logs must be allowed to use the key for the invocation log group.
data "aws_iam_policy_document" "ml_key" {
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

resource "aws_kms_key" "ml" {
  description             = "Encrypts ML training data, artifacts and model packages"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.ml_key.json
  tags                    = var.tags
}

resource "aws_kms_alias" "ml" {
  name          = "alias/${var.name}-ml"
  target_key_id = aws_kms_key.ml.key_id
}

resource "aws_s3_bucket" "artifacts" {
  bucket = "${var.name}-ml-artifacts-${local.account_id}"
  tags   = var.tags
}

resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  # Versioning means a model package always points at the exact bytes it was
  # registered with, even if a later run writes to the same key.
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.ml.arn
    }
    # One data key per bucket rather than per object: same protection, a
    # fraction of the KMS request cost.
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    id     = "expire-superseded-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 180
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

data "aws_iam_policy_document" "artifacts_tls_only" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  policy = data.aws_iam_policy_document.artifacts_tls_only.json
}

# -----------------------------------------------------------------------------
# Model Registry. The pipeline registers every candidate that clears the
# evaluation gate as PendingManualApproval; only an approved package can be
# deployed.
# -----------------------------------------------------------------------------

resource "aws_sagemaker_model_package_group" "claims_triage" {
  model_package_group_name        = var.model_package_group_name
  model_package_group_description = "Claims triage classifier: probability that a claim needs specialist review"
  tags                            = var.tags
}

# -----------------------------------------------------------------------------
# SageMaker execution role, used by the pipeline and by the jobs it launches.
# Scoped to this project's bucket, key, registry group and job types.
# -----------------------------------------------------------------------------

data "aws_iam_policy_document" "sagemaker_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["sagemaker.amazonaws.com"]
    }

    # Confused-deputy protection: only SageMaker acting for this account.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "sagemaker_execution" {
  name               = "${var.name}-sagemaker-execution"
  description        = "Runs the claims-triage pipeline, its jobs and the serving endpoint"
  assume_role_policy = data.aws_iam_policy_document.sagemaker_trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "sagemaker_execution" {
  statement {
    sid       = "ListArtifactBucket"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [aws_s3_bucket.artifacts.arn]
  }

  statement {
    sid       = "ReadWriteArtifacts"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"]
    resources = ["${aws_s3_bucket.artifacts.arn}/*"]
  }

  statement {
    sid       = "UseArtifactKey"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [aws_kms_key.ml.arn]
  }

  # Framework images live in AWS-owned ECR registries in other accounts, so
  # the pull permissions cannot be narrowed to a repository in this account.
  statement {
    sid = "PullFrameworkImages"
    actions = [
      "ecr:GetAuthorizationToken",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
      "ecr:BatchCheckLayerAvailability",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "WriteJobLogs"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws/sagemaker/*"]
  }

  statement {
    sid       = "PublishJobMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]

    condition {
      test     = "StringLike"
      variable = "cloudwatch:namespace"
      values   = ["/aws/sagemaker/*"]
    }
  }

  statement {
    sid = "RunPipelineJobs"
    actions = [
      "sagemaker:CreateProcessingJob",
      "sagemaker:DescribeProcessingJob",
      "sagemaker:StopProcessingJob",
      "sagemaker:CreateTrainingJob",
      "sagemaker:DescribeTrainingJob",
      "sagemaker:StopTrainingJob",
      "sagemaker:AddTags",
    ]
    resources = [
      "${local.sagemaker}:processing-job/*",
      "${local.sagemaker}:training-job/*",
    ]
  }

  statement {
    sid = "RegisterModels"
    actions = [
      "sagemaker:CreateModelPackage",
      "sagemaker:DescribeModelPackage",
      "sagemaker:DescribeModelPackageGroup",
      "sagemaker:ListModelPackages",
      "sagemaker:AddTags",
    ]
    resources = [
      aws_sagemaker_model_package_group.claims_triage.arn,
      "${local.sagemaker}:model-package/${var.model_package_group_name}/*",
    ]
  }

  # Jobs launched by the pipeline run as this same role.
  statement {
    sid       = "PassSelfToSageMaker"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.sagemaker_execution.arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["sagemaker.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "sagemaker_execution" {
  name   = "claims-triage"
  role   = aws_iam_role.sagemaker_execution.id
  policy = data.aws_iam_policy_document.sagemaker_execution.json
}

# -----------------------------------------------------------------------------
# Bedrock guardrail for the assistant. Applied server-side to prompts and
# answers, so the policy holds whatever the client code does.
# -----------------------------------------------------------------------------

resource "aws_bedrock_guardrail" "assistant" {
  name                      = "${var.name}-assistant"
  description               = "Prompt-attack filtering and PII handling for the document assistant"
  blocked_input_messaging   = "This request can't be processed because it contains content that isn't allowed."
  blocked_outputs_messaging = "The answer was withheld because it contained content that isn't allowed."

  content_policy_config {
    # Prompt attacks only make sense on input: the model's own output is not
    # an attempt to override its instructions.
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = "HIGH"
      output_strength = "NONE"
    }
    filters_config {
      type            = "INSULTS"
      input_strength  = "MEDIUM"
      output_strength = "MEDIUM"
    }
    filters_config {
      type            = "MISCONDUCT"
      input_strength  = "MEDIUM"
      output_strength = "MEDIUM"
    }
  }

  # Payment data is blocked outright; contact details are anonymised so a
  # question that happens to contain an email address still gets an answer.
  sensitive_information_policy_config {
    pii_entities_config {
      type   = "CREDIT_DEBIT_CARD_NUMBER"
      action = "BLOCK"
    }
    pii_entities_config {
      type   = "INTERNATIONAL_BANK_ACCOUNT_NUMBER"
      action = "BLOCK"
    }
    pii_entities_config {
      type   = "EMAIL"
      action = "ANONYMIZE"
    }
    pii_entities_config {
      type   = "PHONE"
      action = "ANONYMIZE"
    }
  }

  tags = var.tags
}

# The service pins a published version rather than DRAFT, so editing the
# guardrail in the console cannot change production behaviour unreviewed.
resource "aws_bedrock_guardrail_version" "assistant" {
  guardrail_arn = aws_bedrock_guardrail.assistant.guardrail_arn
  description   = "Managed by Terraform"
}

# -----------------------------------------------------------------------------
# Bedrock invocation logging: who called which model, when, and how many
# tokens. Prompt and answer bodies are deliberately not delivered — the
# metadata is enough for audit and cost attribution, and the bodies may hold
# personal data.
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "bedrock_invocations" {
  name              = "/aws/bedrock/${var.name}/invocations"
  retention_in_days = 90
  kms_key_id        = aws_kms_key.ml.arn
  tags              = var.tags
}

data "aws_iam_policy_document" "bedrock_logging_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "bedrock_logging" {
  name               = "${var.name}-bedrock-invocation-logging"
  assume_role_policy = data.aws_iam_policy_document.bedrock_logging_trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "bedrock_logging" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.bedrock_invocations.arn}:*"]
  }
}

resource "aws_iam_role_policy" "bedrock_logging" {
  name   = "write-invocation-logs"
  role   = aws_iam_role.bedrock_logging.id
  policy = data.aws_iam_policy_document.bedrock_logging.json
}

resource "aws_bedrock_model_invocation_logging_configuration" "this" {
  logging_config {
    text_data_delivery_enabled      = false
    image_data_delivery_enabled     = false
    embedding_data_delivery_enabled = false

    cloudwatch_config {
      log_group_name = aws_cloudwatch_log_group.bedrock_invocations.name
      role_arn       = aws_iam_role.bedrock_logging.arn
    }
  }

  depends_on = [aws_iam_role_policy.bedrock_logging]
}
