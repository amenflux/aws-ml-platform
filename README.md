# AWS ML Platform

> **Public preview.** A rebuilt version of a platform from a client engagement:
> no client code, data or configuration. CI checks everything up to the AWS
> boundary (tests, scans, Terraform validation, the Helm chart against a real
> Kubernetes API server); the AWS jobs run once an account is connected.

A production-grade platform on AWS for running both generative-AI and classic
machine-learning workloads: a retrieval-augmented document assistant on Amazon
Bedrock, and a claims-triage classifier trained with SageMaker Pipelines and
served from a SageMaker endpoint. Both sit behind one observable inference
API on Amazon EKS. Everything is provisioned with Terraform and shipped through
GitHub Actions.

The interesting problems are in the platform around the models: identity,
network boundaries, promotion gates, drift detection, and telemetry that can
tell a slow model from a slow service.

```mermaid
flowchart LR
  subgraph GitHub
    GA[GitHub Actions<br/>OIDC, no keys]
  end
  subgraph AWS["AWS (eu-central-1)"]
    subgraph VPC["VPC — private subnets"]
      subgraph EKS["Amazon EKS"]
        API[inference-api<br/>FastAPI, HPA]
        Q[(Qdrant<br/>gp3)]
        DJ[drift CronJob]
        MON[Prometheus<br/>Alertmanager<br/>Grafana]
      end
    end
    BR[Amazon Bedrock<br/>Nova Lite + Titan<br/>Guardrail]
    SMP[SageMaker Pipelines<br/>Model Registry]
    SME[SageMaker<br/>serverless endpoint]
    CW[CloudWatch<br/>logs, metrics, alarms]
    SNS[SNS alerts]
  end
  GA -->|terraform / helm / images| EKS
  GA -->|train / promote| SMP
  SMP -->|approved model| SME
  API --> Q
  API --> BR
  API --> SME
  API -->|inference log| CW
  DJ -->|Logs Insights + baseline| CW
  MON -->|scrape| API
  MON -->|query| CW
  CW --> SNS
  MON --> SNS
```

---

## What runs where

| Path | Purpose |
|---|---|
| [`services/inference-api`](services/inference-api) | FastAPI service: `/generate`, `/ask`, `/ingest`, `/claims/score`, `/metrics` |
| [`ml/`](ml) | Claims-triage SageMaker pipeline, promotion script and drift job ([details](ml/README.md)) |
| [`infra/`](infra) | Terraform: bootstrap (state, OIDC), modules (network, EKS, ML, observability), `envs/dev` |
| [`deploy/helm/inference-api`](deploy/helm/inference-api) | Application chart: Deployment, HPA, PDB, ingress, NetworkPolicy, ServiceMonitor, alert rules, dashboards, drift CronJob |
| [`deploy/platform`](deploy/platform) | Pinned cluster add-ons: AWS Load Balancer Controller, External Secrets, kube-prometheus-stack, Qdrant |
| [`.github/workflows`](.github/workflows) | CI, security scanning, Terraform plan/apply, deploy, train, promote |
| [`docs/`](docs) | [Architecture](docs/architecture.md), [decision records](docs/adr), [runbooks](docs/runbooks), [failure-injection exercises](docs/exercises) and [postmortem template](docs/postmortems/TEMPLATE.md) |

## How a change ships

| Change | Pull request | Merge to `main` |
|---|---|---|
| Service code | lint, integration tests, feature-contract check, Checkov, Trivy | build arm64 image → scan → push to ECR → `helm upgrade --atomic` with Terraform-published values → smoke test |
| Infrastructure | `fmt`, `validate`, Checkov, `terraform plan` (read-only role) in the job summary | `terraform apply` in the `dev-infra` environment after approval |
| Cluster platform | chart validated against the pinned CRD versions | `platform` workflow upgrades the pinned add-ons (also weekly, to revert manual changes) |
| Model code | ML tests: train, evaluate and serve a real model on synthetic data; build the pipeline definition | `ml-train` upserts the SageMaker Pipeline and starts a run |
| Model release | — | a person approves the package in the Model Registry, then runs `ml-promote` |

AWS-facing jobs run only once the repository is connected to an account, so a
fresh clone or a fork has a green pipeline from day one.

## Running locally

Requires Docker and [Ollama](https://ollama.com) with a chat and an embedding model
(`ollama pull llama3.2:3b && ollama pull all-minilm`). Locally the service uses
the OpenAI-compatible backend; in the cluster the same image runs with
`LLM_PROVIDER=bedrock`.

```bash
docker compose up -d --build
python scripts/seed_rag.py          # index README.md and docs/architecture.md
make test                           # service, ML and contract tests
```

| Service    | URL                     | Notes                          |
|------------|-------------------------|--------------------------------|
| API        | http://localhost:8000   | Swagger UI at `/docs`          |
| Prometheus | http://localhost:9090   | Targets under Status → Targets |
| Grafana    | http://localhost:3000   | `admin` / `admin`              |

```bash
curl -X POST localhost:8000/ask \
  -H 'Content-Type: application/json' \
  -d '{"question": "What does llm_requests_in_flight measure?"}'
```

## Deploying to AWS

See [infra/README.md](infra/README.md): bootstrap the state bucket and CI
roles once, apply `envs/dev`, then set the repository variables the workflows
read. From there every merge deploys itself.

---

## Retrieval-augmented generation

A model only knows what it saw during training. RAG is how it answers questions
about documents it has never seen — without fine-tuning and without trying to fit
an entire corpus into the prompt.

The pipeline has two halves that run at different times:

```
INGESTION  (once, ahead of time)      POST /ingest
    document ─▶ chunks ─▶ embeddings ─▶ Qdrant

QUERY      (on every question)        POST /ask
    question ─▶ embedding ─▶ nearest chunks ─▶ prompt ─▶ answer + sources
```

```bash
curl -X POST localhost:8000/ask \
  -H 'Content-Type: application/json' \
  -d '{"question": "What does llm_requests_in_flight measure?"}'
```

```json
{
  "answer": "It is a saturation signal: the number of model calls...",
  "sources": [
    { "source": "README.md", "score": 0.7412 },
    { "source": "README.md", "score": 0.6108 }
  ],
  "timings": { "retrieval_seconds": 0.081, "generation_seconds": 4.902 }
}
```

### Design decisions

**Chunking is the highest-leverage knob.** Text is split on paragraph boundaries
first and only then packed to `CHUNK_SIZE`, because slicing blindly every N
characters cuts sentences in half. Chunks that are too large retrieve irrelevant
filler that dilutes the prompt; chunks that are too small lose the context that
made the passage meaningful. `CHUNK_OVERLAP` carries the tail of each chunk into
the next so a passage straddling a boundary survives intact in one of the two.

**Cosine distance** compares the *angle* between vectors rather than their
magnitude — which is what "similar meaning" means for embeddings, independent of
passage length.

**The payload travels with the vector.** A vector is not human-readable, so each
point stores its original text and source alongside the embedding. That is what
lets a search return something that can be put into a prompt and cited.

**The grounding instruction is what makes it RAG.** The assembled prompt tells the
model to answer *only* from the retrieved context and to say so plainly when the
answer is not there. Without that line the model quietly falls back on its
training data and the citations become decoration.

**Answers carry their sources.** Returning the matched passages and their
similarity scores makes an answer auditable — the caller can check the claim
against the passage it came from.

**The vector dimension is derived, not hardcoded.** The collection is created
from the width of the first embedding returned, so changing `EMBEDDING_MODEL`
needs no code change.

**Retrieval doubles as a confidence check.** Before generating, `/ask` compares
the best chunk's score against `RAG_MIN_SCORE`. Below it, the request is refused
outright with no model call — retrieval has already answered "is this in the
corpus at all?", and generating anyway both wastes tokens and invites the model
to improvise from weakly-related text. Measured locally on `llama3.2:3b` against this corpus:

| Question | Top score | Outcome | Cost |
|---|---|---|---|
| Covered by the documents | 0.59 | answered with sources | 899 prompt tokens, 7.0s |
| Not covered at all       | 0.16 | refused                | 0 tokens, 0.36s |

---

---

## Observability

The service exports platform metrics on `/metrics`; AWS-managed services
publish to CloudWatch. Grafana reads both — nothing is copied between them
([ADR 2](docs/adr/0002-grafana-reads-cloudwatch.md)).

| Metric | Type | Purpose |
|---|---|---|
| `http_requests_total`, `http_request_duration_highr_seconds` | counter, histogram | Traffic, errors and end-to-end latency by route |
| `llm_request_duration_seconds{model}` | histogram | **Model call only** — isolates the model from the service |
| `llm_tokens_total{type,model}`, `llm_tokens_per_second{model}` | counter, histogram | Token volume and generation throughput |
| `llm_requests_in_flight` | gauge | Saturation: model calls waiting right now |
| `llm_cost_usd_total{model}` | counter | Estimated spend from a per-model price table |
| `llm_errors_total{model,error_type}` | counter | Failures by exception class (throttling vs IAM vs timeout) |
| `llm_guardrail_interventions_total{model}` | counter | Prompts or answers the guardrail replaced — not errors |
| `rag_embedding_duration_seconds`, `rag_retrieval_duration_seconds` | histogram | Each retrieval stage timed separately |
| `rag_top_score` | histogram | **Retrieval quality** — similarity of the best match |
| `rag_low_confidence_total`, `rag_corpus_chunks` | counter, gauge | Refused questions; corpus size read from the store |
| `claims_scoring_duration_seconds` | histogram | Round trip to the SageMaker endpoint, cold starts included |
| `claims_needs_review_probability` | histogram | Prediction distribution — live prediction drift |
| `claims_routed_total{route}` | counter | Fast track vs specialist review |

From CloudWatch: Bedrock `Invocations`, `InvocationLatency`, `InvocationThrottles`
and token counts; SageMaker `ModelLatency`, `OverheadLatency` and 4xx/5xx; and the
drift job's `ClaimsTriage/FeatureDriftPSI`, `MaxFeatureDriftPSI` and `SampleCount`.

Alert rules ship with the chart and CloudWatch alarms with Terraform; both
route to one SNS topic, and every alert links to its [runbook](docs/runbooks).

## Configuration

| Variable | Default | Description |
|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` (any OpenAI-compatible server) or `bedrock` |
| `OPENAI_BASE_URL` | `http://localhost:11434/v1` | Model server for the `openai` backend |
| `DEFAULT_MODEL` | `llama3.2:3b` | Chat model; `eu.amazon.nova-lite-v1:0` in the cluster |
| `EMBEDDING_MODEL` | `all-minilm` | `amazon.titan-embed-text-v2:0` in the cluster |
| `EMBEDDING_DIMENSIONS` | `512` | Titan V2 output size |
| `BEDROCK_GUARDRAIL_ID`, `BEDROCK_GUARDRAIL_VERSION` | — | Guardrail applied to every Bedrock call |
| `QDRANT_URL` | `http://localhost:6333` | Vector store; `:memory:` in tests |
| `CHUNK_SIZE`, `CHUNK_OVERLAP` | `800`, `150` | Chunking window and carry-over (characters) |
| `RAG_MIN_SCORE` | `0.25` | Similarity floor below which a question is refused |
| `CLAIMS_ENDPOINT_NAME` | — | SageMaker endpoint; unset disables `/claims/score` |
| `CLAIMS_REVIEW_THRESHOLD` | `0.5` | Probability at which a claim goes to specialist review |

## Tech stack

**AWS:** EKS · Bedrock (Nova, Titan, Guardrails) · SageMaker (Pipelines, Model Registry, serverless inference) · CloudWatch · S3 · KMS · Secrets Manager · ECR · IAM · SNS · VPC endpoints  
**Platform:** Terraform · Helm · Kubernetes · External Secrets · GitHub Actions (OIDC) · Prometheus · Alertmanager · Grafana · Qdrant  
**Code:** Python 3.11 · FastAPI · Pydantic · scikit-learn · boto3 · pytest · Ruff  
**Security:** Checkov · Trivy · Gitleaks · Dependabot · Pod Security Standards · NetworkPolicy
