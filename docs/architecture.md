# Architecture

## Workloads

| Workload | What it does | Runs on |
|---|---|---|
| **Document assistant** (`/ask`, `/ingest`, `/generate`) | Retrieval-augmented answers over an indexed document corpus, with sources | Inference API on EKS → Amazon Bedrock (Nova Lite via EU inference profile, Titan Text Embeddings V2), Qdrant in-cluster |
| **Claims triage** (`/claims/score`) | Probability that a claim needs specialist review, and the resulting route | Inference API on EKS → SageMaker serverless endpoint |
| **Training pipeline** | Preprocess → train → evaluate → AUC gate → register | SageMaker Pipelines, triggered from GitHub Actions |
| **Drift job** | Daily PSI per feature against the serving model's baseline | Kubernetes CronJob → CloudWatch |

## Request path

```
client ─▶ internal ALB ─▶ inference-api pod ─┬─▶ Qdrant (StatefulSet, gp3)
                                             ├─▶ bedrock-runtime  ─┐
                                             └─▶ sagemaker.runtime ┴─ VPC interface endpoints
```

The API is the only caller of the models. That gives one place to validate input, apply the guardrail, record metrics and write the inference log.

## Model lifecycle

```
push to ml/ ─▶ ml-train ─▶ SageMaker Pipeline
                             Preprocess ─▶ Train ─▶ Evaluate ─▶ AUC ≥ MinAuc?
                                                                 ├─ no  ─▶ Fail
                                                                 └─ yes ─▶ Register (PendingManualApproval)
person reviews evaluation.json, approves in the Model Registry
ml-promote (environment approval) ─▶ deploy_endpoint.py
                             new Model + EndpointConfig ─▶ update endpoint (no downtime)
                             once InService: copy that model's baseline to serving/baseline.json
```

Approval in the registry is the control. `deploy_endpoint.py` re-checks it even when given an explicit ARN.

## Drift path

```
inference-api ─▶ stdout JSON {event: claim_scored, features} ─▶ Fluent Bit ─▶ CloudWatch Logs
drift CronJob (daily) ─▶ Logs Insights (24h) + serving/baseline.json ─▶ PSI per feature
                       ─▶ CloudWatch metrics ClaimsTriage/* ─▶ alarms ─▶ SNS
                                                            └─▶ Grafana (CloudWatch data source)
```

## Observability

| Signal | Source | Where it is seen | Alerting |
|---|---|---|---|
| API latency, errors, saturation | Prometheus (ServiceMonitor) | Grafana *Inference API* | PrometheusRule → Alertmanager → SNS |
| Tokens, cost, guardrail interventions | Prometheus | Grafana *Inference API* | PrometheusRule |
| Retrieval quality, refusals | Prometheus | Grafana *Inference API* | PrometheusRule |
| Bedrock invocations, latency, throttles | CloudWatch `AWS/Bedrock` | Grafana *AWS models* | CloudWatch alarm → SNS |
| Endpoint latency, errors, cold starts | CloudWatch `AWS/SageMaker` | Grafana *AWS models* | CloudWatch alarm → SNS |
| Feature drift | CloudWatch `ClaimsTriage` | Grafana *AWS models* | CloudWatch alarm → SNS |
| Logs | CloudWatch Logs (Container Insights) | Logs Insights | — |
| Bedrock audit (who, which model, tokens) | Bedrock invocation logs, metadata only | CloudWatch Logs | — |

Both alert sources publish to one SNS topic, so there is one subscription to manage.

## Security

- **No long-lived credentials.** GitHub Actions federates through OIDC. Pods get credentials from EKS Pod Identity, one role per service account ([ADR 3](adr/0003-pod-identity.md)).
- **Separation of CI duties.** Pull requests can only `terraform plan`, with a read-only role. Apply runs only in the `dev-infra` GitHub environment, and deploys, training and promotion only in `dev`. Both require a reviewer, and a `dev` job cannot assume the apply role.
- **Secrets.** Only two values cannot be replaced by an identity: the Qdrant API key and the Grafana admin login. They live in Secrets Manager under their own KMS key, External Secrets syncs them into Kubernetes, and the API reads its key from a mounted file. Terraform creates the secrets but never sees their values ([ADR 7](adr/0007-secrets-manager-with-external-secrets.md)).
- **One owner per value.** Terraform publishes the deploy configuration (repositories, model IDs, guardrail version, network CIDR, log group, baseline location) to SSM. Helm and the workflows read it rather than retyping it, so IAM, alarms and runtime configuration cannot disagree.
- **Network.** Nodes sit in private subnets. AWS APIs are reached through VPC endpoints. The API pods have a default-deny NetworkPolicy, enforced by the VPC CNI. The Kubernetes API's public endpoint is restricted to an allow-list.
- **Data.** Customer-managed KMS keys for state, ML artefacts, logs and the alert topic. Buckets deny non-TLS access and block public access. Bedrock invocation logs exclude prompt and answer bodies.
- **GenAI.** A Bedrock guardrail filters prompt attacks, blocks payment card and IBAN numbers, and anonymises e-mail addresses and phone numbers. The service pins a published guardrail version, not DRAFT.
- **Workloads.** The `inference` namespace enforces the *restricted* Pod Security Standard: non-root, read-only root filesystem, all capabilities dropped, RuntimeDefault seccomp.
- **Supply chain.** Immutable ECR tags. Images are scanned with Trivy before they are pushed. Checkov runs on Terraform, rendered manifests, Dockerfiles and workflows. Gitleaks scans the full history. Dependabot covers pip, Docker, Terraform and Actions.

## Decisions

See [adr/](adr/).
