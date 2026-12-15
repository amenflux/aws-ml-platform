# Claims-triage drift

**Alerts:** `<env>-claims-feature-drift` (PSI > 0.2), `<env>-claims-drift-job-silent` (no report for a day), `ClaimsRoutingShift` (Prometheus).

## Reading PSI

| PSI | Meaning |
|---|---|
| < 0.1 | No meaningful change |
| 0.1 – 0.2 | Moderate shift: watch it |
| > 0.2 | Significant shift: investigate |

## Triage

1. *AWS models* dashboard → *Feature drift (PSI) — by feature*. Which features moved?
2. Is it real-world change or a data problem?
   - A feature jumped overnight (for example `channel_online` to 100%) → most likely an upstream change: a new intake form, a default value, a unit change. Talk to the owning team before retraining.
   - A gradual move across several features → the population is changing. That is what retraining is for.
3. Does it matter? *Routing decisions* and *Predicted review probability* on the Inference API dashboard show whether predictions moved. A shift in a feature the model barely uses can be harmless.

## Act

- **Retrain:** run the **ml-train** workflow on refreshed data. Review the candidate's evaluation report, approve it in the Model Registry, then run **ml-promote**. Promotion resets the baseline to the new training data.
- **Upstream bug:** fix it at the source. Retraining on broken inputs teaches the model the bug.

## Drift job silent

```
kubectl -n inference get cronjob claims-drift-job
kubectl -n inference get jobs --sort-by=.metadata.creationTimestamp | tail -3
kubectl -n inference logs job/<latest>
```

Common causes: the baseline object is missing (no model promoted yet), IAM (check the Pod Identity association for `claims-drift-job`), or fewer than `MIN_SAMPLES` claims scored, in which case the job reports `SampleCount` but no PSI.
