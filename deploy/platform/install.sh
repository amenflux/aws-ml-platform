#!/usr/bin/env bash
# Installs the cluster platform: load balancing, storage, monitoring and the
# vector store. Idempotent; run on every deploy so drift from the pinned
# versions is corrected.
#
# Usage: deploy/platform/install.sh   (expects kubectl pointed at the cluster)
# Requires: CLUSTER_NAME, AWS_REGION, VPC_ID, ALERTS_TOPIC_ARN,
#           QDRANT_API_KEY_SECRET, GRAFANA_ADMIN_SECRET
set -euo pipefail

: "${CLUSTER_NAME:?}" "${AWS_REGION:?}" "${VPC_ID:?}" "${ALERTS_TOPIC_ARN:?}"
: "${QDRANT_API_KEY_SECRET:?}" "${GRAFANA_ADMIN_SECRET:?}"

HERE="$(cd "$(dirname "$0")" && pwd)"

# Pinned chart versions, shared with CI. Bumped by pull request, never floating.
# shellcheck source=deploy/platform/versions.env
source "$HERE/versions.env"

kubectl apply -f "$HERE/namespaces.yaml" -f "$HERE/storageclass-gp3.yaml"

helm upgrade --install aws-load-balancer-controller aws-load-balancer-controller \
  --repo https://aws.github.io/eks-charts --version "$LBC_VERSION" \
  --namespace kube-system \
  --values "$HERE/values/aws-load-balancer-controller.yaml" \
  --set clusterName="$CLUSTER_NAME" \
  --set region="$AWS_REGION" \
  --set vpcId="$VPC_ID" \
  --wait

# Secrets first: Grafana and Qdrant read theirs at start (ADR 7).
helm upgrade --install external-secrets external-secrets \
  --repo https://charts.external-secrets.io --version "$ESO_VERSION" \
  --namespace external-secrets \
  --values "$HERE/values/external-secrets.yaml" \
  --wait

envsubst '${AWS_REGION} ${QDRANT_API_KEY_SECRET} ${GRAFANA_ADMIN_SECRET}' <"$HERE/secrets.yaml" | kubectl apply -f -
# Fails here, with the reason in the ExternalSecret's status, if a value was
# never set (scripts/set-secret.sh), rather than later as a crash-looping pod.
kubectl wait --for=condition=Ready --timeout=2m -n inference externalsecret/qdrant-api-key
kubectl wait --for=condition=Ready --timeout=2m -n monitoring externalsecret/grafana-admin

# Generated here because the topic ARN carries the account ID and the region
# belongs to the environment; neither belongs in a committed values file.
alertmanager_values="$(mktemp)"
trap 'rm -f "$alertmanager_values"' EXIT
cat >"$alertmanager_values" <<YAML
alertmanager:
  config:
    route:
      receiver: sns
      group_by: [alertname, namespace]
      group_wait: 30s
      group_interval: 5m
      repeat_interval: 4h
      routes:
        # Watchdog always fires by design; it proves the pipeline is alive
        # and must not page.
        - receiver: "null"
          matchers: ['alertname = "Watchdog"']
    receivers:
      - name: "null"
      - name: sns
        sns_configs:
          - topic_arn: ${ALERTS_TOPIC_ARN}
            sigv4:
              region: ${AWS_REGION}
            subject: '[{{ .Status | toUpper }}] {{ .CommonLabels.alertname }}'
grafana:
  # authType "default" uses the AWS SDK credential chain, which picks up the
  # Pod Identity credentials: no keys in Grafana's configuration.
  additionalDataSources:
    - name: CloudWatch
      uid: cloudwatch
      type: cloudwatch
      access: proxy
      jsonData:
        authType: default
        defaultRegion: ${AWS_REGION}
YAML

helm upgrade --install kube-prometheus-stack \
  oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack --version "$KPS_VERSION" \
  --namespace monitoring \
  --values "$HERE/values/kube-prometheus-stack.yaml" \
  --values "$alertmanager_values" \
  --wait --timeout 10m

helm upgrade --install qdrant qdrant \
  --repo https://qdrant.github.io/qdrant-helm --version "$QDRANT_VERSION" \
  --namespace inference \
  --values "$HERE/values/qdrant.yaml" \
  --wait
