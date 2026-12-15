#!/usr/bin/env bash
# Writes a new random value into one of the platform's Secrets Manager secrets:
# once after the first `terraform apply`, and again to rotate it. The value is
# generated here and sent straight to Secrets Manager; it is never printed,
# never written to disk and never part of Terraform state (ADR 7).
#
# Usage: scripts/set-secret.sh qdrant-api-key|grafana-admin
#   (AWS credentials for the account; names from `terraform output secret_names`)
# Then follow docs/runbooks/rotate-secrets.md to roll the consumers.
set -euo pipefail

ENVIRONMENT="${ENVIRONMENT:-dev}"
NAME="${1:?usage: scripts/set-secret.sh qdrant-api-key|grafana-admin}"
SECRET_ID="aws-ml-platform-${ENVIRONMENT}/${NAME}"

random_value() { openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-40; }

case "$NAME" in
  qdrant-api-key)
    value="$(random_value)"
    ;;
  grafana-admin)
    value="$(printf '{"admin-user":"admin","admin-password":"%s"}' "$(random_value)")"
    ;;
  *)
    echo "unknown secret: $NAME" >&2
    exit 2
    ;;
esac

# The value goes in through stdin, so it never appears in the process list.
# printf, not a here-string: a here-string appends a newline, which would
# become part of the key and fail every comparison against it.
printf '%s' "$value" | aws secretsmanager put-secret-value \
  --secret-id "$SECRET_ID" \
  --secret-string "file:///dev/stdin" \
  --query VersionId --output text

echo "New version of $SECRET_ID stored. External Secrets picks it up within the hour;" >&2
echo "docs/runbooks/rotate-secrets.md forces the sync and restarts the consumers." >&2
