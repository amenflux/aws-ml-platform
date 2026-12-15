# 5. Model backends behind one interface

**Status:** accepted

## Context

The assistant runs on Amazon Bedrock in the cluster. Development and CI should not need AWS credentials or incur per-token cost.

## Decision

`app/llm.py` defines `ChatModel` and `Embedder`. There are two implementations: an OpenAI-compatible client (Ollama locally, or vLLM if a model is self-hosted later), and Bedrock through the Converse API with Titan embeddings. `LLM_PROVIDER` selects one at startup.

## Consequences

- Metrics, logs and the HTTP contract are the same on both backends. The local Grafana dashboard is the cluster dashboard.
- Converse gives one request shape across Bedrock model families, so changing `DEFAULT_MODEL` is configuration.
- Guardrail interventions are a first-class outcome (`blocked: true`), counted separately from errors.
- The chat model is an EU cross-region inference profile, so requests are processed only in EU regions. The embedding model is invoked in-region.
