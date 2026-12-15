# -----------------------------------------------------------------------------
# Identities for the add-ons. EKS Pod Identity rather than IRSA: no OIDC
# provider per cluster, no role-ARN annotations on service accounts, and the
# same role can be reused across clusters.
# -----------------------------------------------------------------------------

module "ebs_csi_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                      = "${var.cluster_name}-ebs-csi"
  attach_aws_ebs_csi_policy = true

  tags = var.tags
}

module "cloudwatch_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                                       = "${var.cluster_name}-cloudwatch-observability"
  attach_aws_cloudwatch_observability_policy = true

  tags = var.tags
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.30.2"

  name               = var.cluster_name
  kubernetes_version = var.kubernetes_version

  vpc_id     = var.vpc_id
  subnet_ids = var.private_subnet_ids

  # Public endpoint restricted to known CIDRs for operators and CI; nodes and
  # pods reach the API through the private endpoint inside the VPC.
  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.api_allowed_cidrs
  endpoint_private_access      = true

  # Audit logs answer "who changed what in the cluster" after an incident;
  # authenticator logs answer "who was that". The api log type mostly repeats
  # controller traffic and is the costliest to ingest, so it is left off.
  enabled_log_types                      = ["audit", "authenticator"]
  cloudwatch_log_group_retention_in_days = 30

  # Access entries replace the aws-auth ConfigMap: access is managed through
  # the EKS API, so it lives in Terraform and cannot be broken by a bad edit.
  authentication_mode                      = "API"
  enable_cluster_creator_admin_permissions = true
  access_entries                           = var.access_entries

  addons = {
    # The CNI and the Pod Identity agent must be running before nodes join,
    # or the first pods start without networking or credentials.
    vpc-cni = {
      before_compute = true
      # Enforce Kubernetes NetworkPolicy with the CNI's eBPF agent; without
      # this the chart's policies are accepted but do nothing.
      configuration_values = jsonencode({
        enableNetworkPolicy = "true"
      })
    }
    eks-pod-identity-agent = {
      before_compute = true
    }
    coredns    = {}
    kube-proxy = {}
    aws-ebs-csi-driver = {
      pod_identity_association = [{
        role_arn        = module.ebs_csi_identity.iam_role_arn
        service_account = "ebs-csi-controller-sa"
      }]
    }
    # CloudWatch agent + Fluent Bit: container logs to CloudWatch Logs and
    # Container Insights metrics, managed and upgraded by EKS.
    amazon-cloudwatch-observability = {
      pod_identity_association = [{
        role_arn        = module.cloudwatch_identity.iam_role_arn
        service_account = "cloudwatch-agent"
      }]
    }
  }

  eks_managed_node_groups = {
    general = {
      ami_type       = "AL2023_ARM_64_STANDARD"
      instance_types = var.node_instance_types

      min_size     = var.node_min_size
      desired_size = var.node_desired_size
      max_size     = var.node_max_size

      # Replace at most one node at a time during AMI or version upgrades, so
      # PodDisruptionBudgets always have somewhere to reschedule to.
      update_config = {
        max_unavailable = 1
      }

      labels = {
        workload = "general"
      }
    }
  }

  tags = var.tags
}

# -----------------------------------------------------------------------------
# AWS Load Balancer Controller identity. The controller itself is installed
# with Helm (deploy/platform), but its AWS permissions belong with the cluster.
# -----------------------------------------------------------------------------

module "load_balancer_controller_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "2.12.0"

  name                            = "${var.cluster_name}-aws-load-balancer-controller"
  attach_aws_lb_controller_policy = true

  associations = {
    controller = {
      cluster_name    = module.eks.cluster_name
      namespace       = "kube-system"
      service_account = "aws-load-balancer-controller"
    }
  }

  tags = var.tags
}
