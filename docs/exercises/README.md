# Failure-injection exercises

Each exercise breaks one thing on purpose in `dev` and checks three claims the
platform makes: the failure is **detected** by the alert we expect, the alert
leads to a **runbook** that works, and the **blast radius** is what the design
says it is. Every run ends with a postmortem in [`../postmortems/`](../postmortems),
written from the [template](../postmortems/TEMPLATE.md), and any runbook fix
it calls for lands in the same pull request.

Run one exercise at a time, announce it in the team channel first, and record
the start time in UTC: detection time is measured from it.

| # | Exercise | Expected alert | Runbook |
|---|---|---|---|
| 1 | [Vector store loss](#1-vector-store-loss) | `KubeStatefulSetReplicasMismatch`, `KubeDeploymentReplicasMismatch` | [inference-api-errors](../runbooks/inference-api-errors.md) |
| 2 | [Model access revoked](#2-model-access-revoked) | `InferenceApiHighErrorRate` | [inference-api-errors](../runbooks/inference-api-errors.md) |
| 3 | [Bedrock throttling](#3-bedrock-throttling) | `<env>-bedrock-throttling`, `LlmRequestsSaturated` | [bedrock-throttling](../runbooks/bedrock-throttling.md) |
| 4 | [Claims endpoint unreachable](#4-claims-endpoint-unreachable) | `ClaimsScoringFailing` | [claims-endpoint](../runbooks/claims-endpoint.md) |
| 5 | [Feature drift](#5-feature-drift) | `<env>-claims-feature-drift`, `ClaimsRoutingShift` | [claims-drift](../runbooks/claims-drift.md) |
| 6 | [Node loss](#6-node-loss) | `KubeNodeNotReady` | — (tests the PodDisruptionBudget and scheduling) |
| 7 | [Secret rotation drill](#7-secret-rotation-drill) | none if done right | [rotate-secrets](../runbooks/rotate-secrets.md) |

---

## 1. Vector store loss

**Hypothesis:** losing Qdrant stops retrieval, nothing else, and the corpus survives a pod restart.
**What the design predicts instead:** `/ready` checks Qdrant, so every API pod fails readiness and leaves the load balancer, `/generate` and `/claims/score` included. The exercise measures that blast radius and decides whether readiness should stop depending on Qdrant.

**Inject:** `kubectl -n inference delete pod qdrant-0`. Second run: also delete its PersistentVolumeClaim.
**Watch:** ALB target health, *HTTP request rate by endpoint*, `rag_corpus_chunks`. With every pod out of the load balancer, no request reaches the API, so `InferenceApiHighErrorRate` cannot fire: check how long detection takes through the replica alerts alone.
**Pass:** API traffic returns by itself once Qdrant is ready; after a pod restart `rag_corpus_chunks` is unchanged; after a volume loss `scripts/seed_rag.py` restores it.

## 2. Model access revoked

**Hypothesis:** an IAM regression on the API's role is detected within 15 minutes and classified correctly.
**Inject:** attach an inline deny for `bedrock:InvokeModel` to the inference-api role.
**Watch:** `llm_errors_total{error_type="AccessDeniedException"}`.
**Pass:** `InferenceApiHighErrorRate` fires; the runbook's error-type step points at IAM, not at Bedrock. **Restore:** remove the deny.

## 3. Bedrock throttling

**Hypothesis:** throttling is distinguishable from a slow model, and the API sheds load instead of queuing without limit.
**Inject:** `loadgen` at 10 times normal concurrency for 20 minutes.
**Watch:** `llm_requests_in_flight`, `llm_errors_total{error_type="ThrottlingException"}`, CloudWatch `InvocationThrottles`.
**Pass:** the CloudWatch alarm reaches SNS; `LlmLatencyHigh` does not fire alone (that would send the on-call to the wrong runbook).

## 4. Claims endpoint unreachable

**Hypothesis:** a failing SageMaker endpoint takes down claims scoring only.
**Inject:** attach an inline deny for `sagemaker:InvokeEndpoint` to the inference-api role.
**Pass:** `ClaimsScoringFailing` fires within 15 minutes; `/ask` keeps answering. **Restore:** remove the deny.

## 5. Feature drift

**Hypothesis:** a real shift in claim data is caught by the next drift run and traced to the feature that moved.
**Inject:** for one day, send claims with `channel_online` fixed at 1 and `claim_amount` tripled; then trigger the CronJob: `kubectl -n inference create job --from=cronjob/claims-drift-job drift-exercise`.
**Pass:** `MaxFeatureDriftPSI` > 0.2 raises the CloudWatch alarm; the *Feature drift (PSI) by feature* panel names both features; the runbook leads to "upstream change", not to retraining.

## 6. Node loss

**Hypothesis:** losing one node leaves the API serving.
**Inject:** `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data`, then terminate the instance.
**Watch:** API availability, Qdrant scheduling.
**Pass:** the PodDisruptionBudget keeps one API pod serving throughout. Expected limit: Qdrant's EBS volume belongs to one availability zone, so Qdrant waits for a node in that zone; measure how long.

## 7. Secret rotation drill

**Hypothesis:** the Qdrant key can be rotated from the runbook alone, and the outage window stays under five minutes.
**Inject:** follow [rotate-secrets.md](../runbooks/rotate-secrets.md) as written, timing each step.
**Pass:** `/ready` returns 200 within five minutes; the runbook needed no step that is not in it.
