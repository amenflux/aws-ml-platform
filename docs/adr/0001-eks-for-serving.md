# 1. Serve on EKS rather than ECS

**Status:** accepted

## Context

The platform runs three kinds of workload: a latency-sensitive API, a stateful vector store, and a scheduled batch job (drift detection). It also needs a monitoring stack (Prometheus, Alertmanager, Grafana) that discovers new services as they are deployed.

## Decision

Run all in-cluster workloads on Amazon EKS with managed node groups on Graviton instances.

## Consequences

- One deployment model (Helm) for the API, the CronJob, Qdrant and the monitoring stack. ServiceMonitors and PrometheusRules ship inside the application chart, so a service brings its own monitoring and alerts.
- StatefulSets with EBS-backed volumes give the vector store durable storage without a separate managed service.
- Cost: the EKS control plane is billed hourly on top of the nodes. For a single small service, ECS on Fargate would be cheaper; the trade is accepted for the shared platform and the portability of the manifests.
- The team must operate Kubernetes upgrades. Mitigated by managed add-ons, managed node groups with `max_unavailable = 1`, and PodDisruptionBudgets.
