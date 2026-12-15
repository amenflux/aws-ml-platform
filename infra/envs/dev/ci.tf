# -----------------------------------------------------------------------------
# Deploy role for GitHub Actions: push images, deploy to the cluster, run the
# training pipeline and promote approved models. Infrastructure changes go
# through the separate plan/apply roles from the bootstrap stack.
# -----------------------------------------------------------------------------

data "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"
}

data "aws_iam_policy_document" "github_deploy_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:environment:dev"]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name                 = "${local.name}-github-deploy"
  description          = "Deploys images, charts and models to the dev environment"
  assume_role_policy   = data.aws_iam_policy_document.github_deploy_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "github_deploy" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "PushImages"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:DescribeImages",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [for repository in aws_ecr_repository.this : repository.arn]
  }

  statement {
    sid       = "ConnectToCluster"
    actions   = ["eks:DescribeCluster"]
    resources = [module.eks.cluster_arn]
  }

  statement {
    sid = "ManageTrainingPipeline"
    actions = [
      "sagemaker:CreatePipeline",
      "sagemaker:UpdatePipeline",
      "sagemaker:DescribePipeline",
      "sagemaker:StartPipelineExecution",
      "sagemaker:DescribePipelineExecution",
      "sagemaker:AddTags",
    ]
    resources = [
      "${local.sagemaker_arn}:pipeline/${local.claims_model}",
      "${local.sagemaker_arn}:pipeline/${local.claims_model}/*",
    ]
  }

  statement {
    sid = "PromoteApprovedModels"
    actions = [
      "sagemaker:ListModelPackages",
      "sagemaker:DescribeModelPackage",
      "sagemaker:CreateModel",
      "sagemaker:DescribeModel",
      "sagemaker:CreateEndpointConfig",
      "sagemaker:DescribeEndpointConfig",
      "sagemaker:CreateEndpoint",
      "sagemaker:UpdateEndpoint",
      "sagemaker:DescribeEndpoint",
      "sagemaker:AddTags",
    ]
    resources = [
      "${local.sagemaker_arn}:model-package/${local.claims_model}/*",
      "${local.sagemaker_arn}:model-package-group/${local.claims_model}",
      "${local.sagemaker_arn}:model/${local.claims_model}-*",
      "${local.sagemaker_arn}:endpoint-config/${local.claims_model}-*",
      "${local.sagemaker_arn}:endpoint/${local.claims_model}",
    ]
  }

  statement {
    sid       = "PassSageMakerRole"
    actions   = ["iam:PassRole"]
    resources = [module.ml.sagemaker_execution_role_arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["sagemaker.amazonaws.com"]
    }
  }

  # Pipeline code is uploaded to the artifact bucket when the definition is
  # built, and promotion copies the approved model's drift baseline.
  statement {
    sid       = "ArtifactBucket"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [module.ml.artifact_bucket_arn]
  }

  statement {
    sid       = "ArtifactObjects"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${module.ml.artifact_bucket_arn}/*"]
  }

  statement {
    sid       = "ArtifactKey"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"]
    resources = [module.ml.kms_key_arn]
  }
}

data "aws_iam_policy_document" "github_deploy_config" {
  statement {
    sid       = "ReadDeployConfiguration"
    actions   = ["ssm:GetParameter"]
    resources = [for parameter in aws_ssm_parameter.deploy : parameter.arn]
  }
}

resource "aws_iam_role_policy" "github_deploy_config" {
  name   = "read-deploy-configuration"
  role   = aws_iam_role.github_deploy.id
  policy = data.aws_iam_policy_document.github_deploy_config.json
}

resource "aws_iam_role_policy" "github_deploy" {
  name   = "deploy"
  role   = aws_iam_role.github_deploy.id
  policy = data.aws_iam_policy_document.github_deploy.json
}
