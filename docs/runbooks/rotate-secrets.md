# Rotating a platform secret

**When:** on a schedule, when someone who knew a value leaves, or when a value may have leaked. Also the first time, after the initial `terraform apply` ([ADR 7](../adr/0007-secrets-manager-with-external-secrets.md)).

## Qdrant API key

Qdrant and the API must change keys together, so expect a short outage of the whole API: `/ready` checks Qdrant, so while the keys differ every API pod leaves the load balancer, `/claims/score` included. Rotate outside business hours.

```bash
scripts/set-secret.sh qdrant-api-key
# Sync now instead of within the hour:
kubectl -n inference annotate externalsecret qdrant-api-key force-sync="$(date +%s)" --overwrite
kubectl -n inference get externalsecret qdrant-api-key          # STATUS SecretSynced
kubectl -n inference rollout restart statefulset/qdrant
kubectl -n inference rollout status statefulset/qdrant
kubectl -n inference rollout restart deployment/inference-api
kubectl -n inference rollout status deployment/inference-api
```

**Check:** `curl -s https://<api>/ready` returns 200, and *Retrieval quality* on the Inference API dashboard shows traffic again.

**If `/ready` stays failing:** the API logs show `UnexpectedResponse` with status 401 or 403, so one side still has the old key. Restart whichever side was not restarted after the ExternalSecret synced.

## Grafana admin

```bash
scripts/set-secret.sh grafana-admin
kubectl -n monitoring annotate externalsecret grafana-admin force-sync="$(date +%s)" --overwrite
kubectl -n monitoring rollout restart deployment/kube-prometheus-stack-grafana
```

Read the new password from Secrets Manager when you need it (`aws secretsmanager get-secret-value`), never from the Kubernetes Secret.

## ExternalSecret not syncing

`kubectl -n <namespace> describe externalsecret <name>`, then read the last event:

- `AccessDeniedException` → the Pod Identity association for `external-secrets/external-secrets` is missing, or the controller started before it existed: `kubectl -n external-secrets rollout restart deployment/external-secrets`.
- `ResourceNotFoundException` → the secret has no value yet: run `scripts/set-secret.sh`.
