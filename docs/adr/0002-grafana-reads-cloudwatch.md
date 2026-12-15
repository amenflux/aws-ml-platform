# 2. Grafana queries CloudWatch directly; nothing is copied into Prometheus

**Status:** accepted

## Context

Two kinds of metrics exist:

- **In-cluster:** the API's `/metrics` (latency, tokens, cost, retrieval quality, routing). Prometheus scrapes these.
- **AWS-managed:** Bedrock invocations, latency and throttles; SageMaker endpoint latency and errors; the drift job's PSI. These are published to CloudWatch by AWS or by the job. They never pass through a pod, so Prometheus cannot scrape them.

The usual way to get both into one view is either to export CloudWatch into Prometheus (YACE or cloudwatch_exporter), or to point Grafana at both.

## Decision

Grafana has two data sources, Prometheus and CloudWatch, and dashboards mix them. The CloudWatch data source authenticates with a read-only role through EKS Pod Identity.

## Consequences

- Each metric lives where it is produced, and is stored once.
- An exporter calls the paid `GetMetricData` API on every scrape, around the clock. Grafana only queries when a dashboard is open or an alert rule evaluates.
- Alerts on AWS-managed metrics are CloudWatch alarms rather than PromQL rules. Both route to the same SNS topic (Alertmanager publishes there too), so there is still one alert channel.
- The "Model latency vs what the API sees" panel overlays Bedrock's `InvocationLatency` with the API's own timing of the model call. Comparing the two answers whether the model is slow or the service is.
