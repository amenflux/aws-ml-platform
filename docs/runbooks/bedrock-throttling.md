# Bedrock throttling or slow generation

**Alerts:** `<env>-bedrock-throttling` (CloudWatch), `LlmLatencyHigh`, `LlmRequestsSaturated` (Prometheus).

## Is it Bedrock or the service?

*AWS models* dashboard → *Model latency vs what the API sees*:

- **Both lines rise together** → Bedrock is slow. Nothing to fix in the cluster.
- **Only the API line rises** → the service is the problem: retries (adaptive retry backs off on throttles), CPU saturation, or network. Check HPA status with `kubectl -n inference get hpa`.

## Throttling

`InvocationThrottles` > 0 means the account's on-demand quota for the model is exhausted. Scaling pods makes it worse, because there are more concurrent callers against the same quota.

1. Check the quota: Service Quotas → Amazon Bedrock → *On-demand InvokeModel requests per minute* (and tokens per minute) for the model.
2. Short term: lower `MAX_OUTPUT_TOKENS`, or move non-critical traffic to a smaller model (`eu.amazon.nova-micro-v1:0`).
3. Long term: request a quota increase, or move to provisioned throughput if the load is steady.

The EU cross-region inference profile already spreads load across EU regions; that is the first lever, and it is already pulled.
