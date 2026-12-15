# 6. Qdrant in the cluster as the vector store

**Status:** accepted

## Context

Options considered: Bedrock Knowledge Bases (with S3 Vectors or OpenSearch Serverless), pgvector on RDS, and Qdrant self-hosted.

## Decision

Qdrant runs in the cluster as a single-replica StatefulSet on an encrypted gp3 volume.

## Consequences

- Chunking, the similarity threshold and the per-stage retrieval metrics (`rag_top_score`, refusal rate) stay in application code. A managed knowledge base would hide exactly the parts that need tuning and observing.
- The same engine runs locally in Compose, in-process in the tests (`:memory:`), and in the cluster.
- A single replica is acceptable because the corpus can be rebuilt from its source documents. The trigger to move to three replicas with replication is the corpus becoming expensive to rebuild.
