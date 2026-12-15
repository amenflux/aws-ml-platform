# Claims-triage endpoint: errors or latency

**Alerts:** `<env>-claims-endpoint-5xx`, `<env>-claims-endpoint-latency` (CloudWatch), `ClaimsScoringFailing` (Prometheus).

## Triage

1. *AWS models* dashboard → *Latency: inference, overhead, end to end*.
   - **`OverheadLatency` spikes and `ModelLatency` is flat** → serverless cold starts after a quiet period. Expected; if it matters, set provisioned concurrency on the endpoint config.
   - **`ModelLatency` rises** → the model container itself. Check the endpoint logs in `/aws/sagemaker/Endpoints/claims-triage`.
2. **4xx rising, not 5xx** → requests the model rejects. The API validates the schema first, so this points to a training/serving mismatch. The `contract` CI job guards against it. Was a model promoted with a different feature set?
3. **5xx right after a promotion** → roll back.

## Roll back a model

The endpoint config of the previous model still exists. Either:

- In the Model Registry, set the bad version to *Rejected* and the previous one back to *Approved*, then run the **ml-promote** workflow. This is the preferred route: it also restores the matching drift baseline.
- Emergency, faster: `aws sagemaker update-endpoint --endpoint-name claims-triage --endpoint-config-name <previous config>`. The drift baseline then belongs to the wrong model until the next promotion.
