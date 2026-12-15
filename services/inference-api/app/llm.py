"""Model backends behind one interface.

Two backends are supported:

  openai   any OpenAI-compatible server: Ollama on a laptop, vLLM in a cluster
  bedrock  Amazon Bedrock, through the Converse API and Titan embeddings

Both return the same Completion, so metrics, logs and the HTTP contract are
identical whichever backend serves a request. Switching is configuration
(LLM_PROVIDER), not code — which is also what keeps local development free.
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from typing import Protocol


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int
    completion_tokens: int
    # True when a Bedrock guardrail replaced the input or the output. The text
    # is then the guardrail's configured message, not the model's answer.
    blocked: bool = False

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class ChatModel(Protocol):
    def complete(self, prompt: str, model: str) -> Completion: ...


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


# ---------------------------------------------------------------------------
# OpenAI-compatible servers
# ---------------------------------------------------------------------------


class OpenAICompatibleChat:
    def __init__(self, base_url: str, api_key: str = "not-needed"):
        from openai import OpenAI

        self._client = OpenAI(base_url=base_url, api_key=api_key)

    def complete(self, prompt: str, model: str) -> Completion:
        response = self._client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
        )
        return Completion(
            text=response.choices[0].message.content or "",
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
        )


class OpenAICompatibleEmbedder:
    def __init__(self, base_url: str, model: str, api_key: str = "not-needed"):
        from openai import OpenAI

        self._client = OpenAI(base_url=base_url, api_key=api_key)
        self._model = model

    def embed(self, texts: list[str]) -> list[list[float]]:
        response = self._client.embeddings.create(model=self._model, input=texts)
        return [item.embedding for item in response.data]


# ---------------------------------------------------------------------------
# Amazon Bedrock
# ---------------------------------------------------------------------------


class BedrockChat:
    """Chat through the Converse API.

    Converse gives one request shape for every model family on Bedrock, so
    changing DEFAULT_MODEL between model providers needs no code change. The
    guardrail is applied server-side on both the prompt and the answer.
    """

    def __init__(
        self,
        client,
        guardrail_id: str | None = None,
        guardrail_version: str = "DRAFT",
        max_tokens: int = 512,
    ):
        self._client = client
        self._guardrail_id = guardrail_id
        self._guardrail_version = guardrail_version
        self._max_tokens = max_tokens

    def complete(self, prompt: str, model: str) -> Completion:
        request = {
            "modelId": model,
            "messages": [{"role": "user", "content": [{"text": prompt}]}],
            "inferenceConfig": {"maxTokens": self._max_tokens},
        }
        if self._guardrail_id:
            request["guardrailConfig"] = {
                "guardrailIdentifier": self._guardrail_id,
                "guardrailVersion": self._guardrail_version,
            }

        response = self._client.converse(**request)

        content = response["output"]["message"]["content"]
        usage = response["usage"]
        return Completion(
            text="".join(block.get("text", "") for block in content),
            prompt_tokens=usage["inputTokens"],
            completion_tokens=usage["outputTokens"],
            blocked=response.get("stopReason") == "guardrail_intervened",
        )


class BedrockEmbedder:
    """Titan Text Embeddings V2.

    The model embeds one text per call, so a batch fans out over a small thread
    pool: ingesting a document costs roughly one round trip per eight chunks
    instead of one per chunk. Normalised vectors make cosine similarity and
    dot product equivalent, and 512 dimensions rather than 1024 halve vector
    storage for a small loss in retrieval quality.
    """

    def __init__(self, client, model: str, dimensions: int = 512, concurrency: int = 8):
        self._client = client
        self._model = model
        self._dimensions = dimensions
        self._concurrency = concurrency

    def _embed_one(self, text: str) -> list[float]:
        response = self._client.invoke_model(
            modelId=self._model,
            contentType="application/json",
            accept="application/json",
            body=json.dumps({"inputText": text, "dimensions": self._dimensions, "normalize": True}),
        )
        return json.loads(response["body"].read())["embedding"]

    def embed(self, texts: list[str]) -> list[list[float]]:
        if len(texts) == 1:
            return [self._embed_one(texts[0])]
        # map() preserves input order, so vectors line up with their chunks.
        with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
            return list(pool.map(self._embed_one, texts))


@cache
def _bedrock_runtime():
    """One client, and one connection pool, for chat and embeddings."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "bedrock-runtime",
        config=Config(
            # Adaptive retries back off client-side on ThrottlingException,
            # which Bedrock returns once the on-demand quota is exhausted.
            retries={"mode": "adaptive", "max_attempts": 5},
            read_timeout=120,
            # Match the 40 worker threads FastAPI runs sync routes on. With the
            # default of 10, calls beyond the tenth open a fresh TLS connection
            # and throw it away afterwards.
            max_pool_connections=40,
        ),
    )


def _provider() -> str:
    provider = os.getenv("LLM_PROVIDER", "openai")
    if provider not in ("openai", "bedrock"):
        raise ValueError(f"unknown LLM_PROVIDER: {provider!r} (expected 'openai' or 'bedrock')")
    return provider


def _openai_base_url() -> str:
    return os.getenv("OPENAI_BASE_URL", "http://localhost:11434/v1")


def build_chat_model() -> ChatModel:
    if _provider() == "bedrock":
        return BedrockChat(
            _bedrock_runtime(),
            guardrail_id=os.getenv("BEDROCK_GUARDRAIL_ID") or None,
            guardrail_version=os.getenv("BEDROCK_GUARDRAIL_VERSION", "DRAFT"),
            max_tokens=int(os.getenv("MAX_OUTPUT_TOKENS", "512")),
        )
    return OpenAICompatibleChat(_openai_base_url())


def build_embedder() -> Embedder:
    model = os.getenv("EMBEDDING_MODEL", "all-minilm")
    if _provider() == "bedrock":
        return BedrockEmbedder(
            _bedrock_runtime(),
            model=model,
            dimensions=int(os.getenv("EMBEDDING_DIMENSIONS", "512")),
        )
    return OpenAICompatibleEmbedder(_openai_base_url(), model)
