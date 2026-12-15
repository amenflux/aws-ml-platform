# Every name another layer depends on is defined once, here. IAM, alarms and
# the deploy configuration published to SSM (deploy_config.tf) are all built
# from these, so Helm, the workflows and the ML scripts never retype them.
locals {
  project     = "aws-ml-platform"
  environment = "dev"
  name        = "${local.project}-${local.environment}"

  # The claims-triage model shares one name across the SageMaker pipeline, the
  # Model Registry group and the serving endpoint.
  claims_model           = "claims-triage"
  drift_metric_namespace = "ClaimsTriage"

  namespaces = {
    inference        = "inference"
    monitoring       = "monitoring"
    external_secrets = "external-secrets"
  }
  service_accounts = {
    inference_api    = "inference-api"
    drift_job        = "claims-drift-job"
    grafana          = "grafana"
    alertmanager     = "alertmanager"
    external_secrets = "external-secrets"
  }

  # Secrets Manager secrets (secrets.tf), by short name. The values are set
  # outside Terraform with scripts/set-secret.sh.
  secrets = {
    qdrant-api-key = "API key Qdrant requires from every caller"
    grafana-admin  = "Grafana admin login, JSON with admin-user and admin-password"
  }
}

module "network" {
  source = "../../modules/network"

  name = local.name
}

module "observability" {
  source = "../../modules/observability"

  name                   = local.name
  cluster_name           = local.name
  bedrock_model_id       = var.chat_model_id
  claims_endpoint_name   = local.claims_model
  drift_metric_namespace = local.drift_metric_namespace
  alert_email            = var.alert_email
}

module "eks" {
  source = "../../modules/eks"

  cluster_name       = local.name
  vpc_id             = module.network.vpc_id
  private_subnet_ids = module.network.private_subnet_ids
  api_allowed_cidrs  = var.api_allowed_cidrs

  access_entries = {
    # The deploy pipeline installs charts that include CRDs, which are
    # cluster-scoped, so its access is cluster-wide.
    github_deploy = {
      principal_arn = aws_iam_role.github_deploy.arn
      policy_associations = {
        cluster_admin = {
          policy_arn   = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }

  # The application log group must exist before the CloudWatch add-on starts
  # shipping logs, or the add-on creates it first and the Terraform-managed
  # group (with our retention and key) fails with "already exists".
  depends_on = [module.observability]
}

module "ml" {
  source = "../../modules/ml"

  name                     = local.name
  model_package_group_name = local.claims_model
}
