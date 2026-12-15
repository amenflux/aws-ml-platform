# Inference API: high error rate

**Alert:** `InferenceApiHighErrorRate` (Prometheus) — more than 5% of requests returning 5xx for 10 minutes.

## Triage

1. **Which route?** Open the *Inference API* dashboard → *HTTP request rate by endpoint*.
   - `/generate` or `/ask` → a model problem. Check *Model errors by type*.
   - `/claims/score` → see [claims-endpoint.md](claims-endpoint.md).
2. **Which error type?** `llm_errors_total` is labelled by exception class:
   - `ThrottlingException` → Bedrock quota, see [bedrock-throttling.md](bedrock-throttling.md).
   - `AccessDeniedException` → IAM. Check that the Pod Identity association exists (`aws eks list-pod-identity-associations --cluster-name <cluster>`) and that the NetworkPolicy still allows `169.254.170.23:80`.
   - `ValidationException` → bad model ID or guardrail version in the ConfigMap. Did the last deploy change `config.*`?
   - `ConnectionError` / `ResponseHandlingException` → Qdrant. `kubectl -n inference get pods -l app.kubernetes.io/name=qdrant`.
   - `UnexpectedResponse` with status 401 or 403 → the API and Qdrant hold different API keys, usually after a rotation. See [rotate-secrets.md](rotate-secrets.md).
3. **Did it start with a deploy?** `helm -n inference history inference-api`.

## Mitigate

- Bad release: `helm -n inference rollback inference-api <previous revision>`.
- Qdrant down: readiness fails, so pods leave the load balancer. Restore Qdrant first; the API recovers by itself.

## Logs

CloudWatch Logs Insights on `/aws/containerinsights/<cluster>/application`:

```
fields @timestamp, @message
| filter kubernetes.container_name = "api" and @message like /status=error/
| sort @timestamp desc
| limit 50
```
