# -----------------------------------------------------------------------------
# Secrets. The platform has two values that cannot be replaced by an identity:
# the Qdrant API key (Qdrant authenticates callers by key, not by IAM) and the
# Grafana admin login. Both live in Secrets Manager under their own KMS key and
# reach the cluster through External Secrets (ADR 7).
#
# Terraform owns each secret's existence, encryption and access, never its
# value: scripts/set-secret.sh writes and rotates the value, so it is not in
# Terraform state, and the read-only plan role never needs to read it.
# -----------------------------------------------------------------------------

data "aws_iam_policy_document" "secrets_key" {
  statement {
    sid       = "AccountAdministration"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }
}

resource "aws_kms_key" "secrets" {
  description             = "Encrypts the platform's Secrets Manager secrets"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.secrets_key.json
}

resource "aws_kms_alias" "secrets" {
  name          = "alias/${local.name}-secrets"
  target_key_id = aws_kms_key.secrets.key_id
}

resource "aws_secretsmanager_secret" "this" {
  for_each = local.secrets

  name                    = "${local.name}/${each.key}"
  description             = each.value
  kms_key_id              = aws_kms_key.secrets.arn
  recovery_window_in_days = 7
}
