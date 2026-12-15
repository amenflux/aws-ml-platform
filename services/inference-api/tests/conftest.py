"""Shared fixtures.

The tests run the real application against a real Qdrant engine (in-process,
via ":memory:"). Only the systems outside the service boundary are replaced:
the model server and AWS. Those are stubbed at the client level, so request
validation, metrics, routing and the retrieval logic all run for real.
"""

import os

# The application reads its configuration at import time, so the environment
# must be set before anything under app/ is imported.
os.environ.setdefault("QDRANT_URL", ":memory:")
os.environ.setdefault("LLM_PROVIDER", "openai")
os.environ.setdefault("OPENAI_BASE_URL", "http://model-server.invalid/v1")
os.environ.setdefault("CLAIMS_ENDPOINT_NAME", "claims-triage")
os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from qdrant_client import QdrantClient

from app import llm, main, rag

VOCABULARY = ["kubernetes", "deployment", "pod", "replica", "terraform", "state", "bucket", "lock"]


class KeywordEmbedder:
    """Deterministic embeddings with one dimension per vocabulary word.

    Texts sharing words land close together, unrelated texts land far apart,
    which is all the retrieval logic needs to be exercised. The small constant
    dimension keeps a text with no vocabulary words from being a zero vector,
    which has no defined cosine similarity.
    """

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(t.lower().count(w)) for w in VOCABULARY] + [0.01] for t in texts]


class ScriptedChat:
    """Stands in for the model server and records what it was asked."""

    def __init__(self):
        self.prompts: list[str] = []
        self.next_completion = llm.Completion(
            text="scripted answer", prompt_tokens=10, completion_tokens=5
        )
        self.error: Exception | None = None

    def complete(self, prompt: str, model: str) -> llm.Completion:
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.next_completion


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch):
    """A fresh, empty vector store for every test."""
    monkeypatch.setattr(rag, "qdrant", QdrantClient(location=":memory:"))
    monkeypatch.setattr(rag, "embedder", KeywordEmbedder())


@pytest.fixture
def chat(monkeypatch) -> ScriptedChat:
    scripted = ScriptedChat()
    monkeypatch.setattr(main, "chat_model", scripted)
    return scripted


@pytest.fixture
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def metric(name: str, **labels) -> float:
    """Current value of a Prometheus sample; metrics are process-global, so
    tests assert on the change, not the absolute value."""
    return REGISTRY.get_sample_value(name, labels) or 0.0
