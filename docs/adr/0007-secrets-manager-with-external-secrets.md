# 7. Secrets Manager for the values an identity cannot replace, synced by External Secrets

**Status:** accepted

## Context

Almost nothing in the platform needs a secret: GitHub Actions federates through OIDC and every pod gets AWS credentials from Pod Identity ([ADR 3](0003-pod-identity.md)). Two values are left over, because the systems that check them do not use IAM:

- the **Qdrant API key**: Qdrant authenticates callers by key. Without one, anything that can reach the pod can read or overwrite the corpus, and the NetworkPolicy is then the only control;
- the **Grafana admin login**: by default the chart generates a password that only the cluster knows.

Options considered: Kubernetes Secrets created by hand or by Helm (the value then lives in a values file or a shell history), the Secrets Store CSI driver (mounts files, but Qdrant and Grafana read their secrets from Kubernetes Secrets or environment variables), and External Secrets.

## Decision

- Both values live in **Secrets Manager**, encrypted with a dedicated customer-managed KMS key.
- **External Secrets** copies them into Kubernetes Secrets (`deploy/platform/secrets.yaml`). Its controller is the only workload whose role can read them, through Pod Identity; the `ClusterSecretStore` carries no credentials.
- **Terraform owns each secret's existence, encryption and access, never its value.** `scripts/set-secret.sh` writes a random value straight to Secrets Manager, first after the initial apply and again to rotate it. The value is never in Terraform state, so the read-only plan role never needs to decrypt it.
- The API reads the key from a **mounted file**, not an environment variable, so it does not show in the pod spec or the process environment.

## Consequences

- Rotation needs a restart: Qdrant and Grafana read their secret at start. Automatic rotation (a rotation Lambda) would change the value under running pods and break every caller until someone restarted them, so rotation is a scripted, runbook-driven step ([rotate-secrets.md](../runbooks/rotate-secrets.md)).
- A missing value fails the platform install at `kubectl wait`, with the reason in the ExternalSecret's status, rather than as a crash-looping pod later.
- Traffic between the API and Qdrant stays inside the pod network over HTTP. The key stops unauthenticated callers; it does not encrypt the connection. Qdrant's TLS is the next step if the corpus ever holds sensitive documents.
