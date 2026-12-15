# 3. EKS Pod Identity for workload credentials

**Status:** accepted

## Context

Pods call Bedrock, SageMaker Runtime, CloudWatch, S3 and SNS. They need AWS credentials that are short-lived and scoped to one workload.

## Decision

Use EKS Pod Identity. Each Kubernetes service account is associated with exactly one IAM role, created next to it in Terraform with exactly the permissions it needs.

| Service account | Role grants |
|---|---|
| `inference/inference-api` | `bedrock:InvokeModel` on the chat profile and embedding model, `bedrock:ApplyGuardrail` on the guardrail, `sagemaker:InvokeEndpoint` on `claims-triage` |
| `inference/claims-drift-job` | Logs Insights on the application log group, read the serving baseline, `PutMetricData` limited to the `ClaimsTriage` namespace |
| `monitoring/grafana` | CloudWatch read-only |
| `monitoring/alertmanager` | `sns:Publish` on the alert topic |
| `kube-system/aws-load-balancer-controller` | the controller's published policy |

## Consequences

- No OIDC provider per cluster and no role ARN annotations: the Helm chart is identical across accounts.
- Credentials are served by the Pod Identity agent on a link-local address, so the API's default-deny NetworkPolicy has to allow egress to `169.254.170.23:80`. Without that rule, every AWS call fails to sign.
