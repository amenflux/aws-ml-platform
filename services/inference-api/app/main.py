"""Inference API — the platform's single entry point for model traffic.

Serves three workloads behind one observable service:

  /generate      plain LLM completion
  /ask, /ingest  retrieval-augmented generation over an indexed corpus
  /claims/score  claims triage with the model served by SageMaker

Every route emits structured logs and Prometheus metrics covering latency,
throughput, saturation, token usage, estimated cost and errors.
"""

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Gauge, Histogram
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel

from app import claims, llm, rag

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

# Configuration comes from the environment so the same image runs unchanged
# on a laptop, in Docker Compose, or in Kubernetes.
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "llama3.2:3b")

# Indicative list prices in USD per 1M tokens as (input, output). Self-hosted
# models have no per-token cost, so the accounting reads zero locally and
# becomes meaningful on Bedrock without any code change.
MODEL_PRICING = {
    "llama3.2:3b": (0.0, 0.0),
    "eu.amazon.nova-micro-v1:0": (0.035, 0.14),
    "eu.amazon.nova-lite-v1:0": (0.06, 0.24),
    "gpt-4o-mini": (0.15, 0.60),
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Publish the corpus size on boot so the gauge is correct after a redeploy
    # rather than only after the next ingest.
    rag_corpus_chunks.set(rag.corpus_size())
    yield


app = FastAPI(title="Inference API", version="0.4.0", lifespan=lifespan)

# Exposes /metrics with request counts, a latency histogram and status codes.
Instrumentator().instrument(app).expose(app)

# ---------------------------------------------------------------------------
# LLM-specific metrics. Generic HTTP instrumentation can't see any of these —
# only the application knows what a token, a model or a dollar is.
# ---------------------------------------------------------------------------

llm_tokens_total = Counter(
    "llm_tokens_total",
    "Total tokens processed by the LLM",
    ["type", "model"],
)

# Times the model call alone, excluding HTTP and serialisation overhead, so a
# slow model is distinguishable from a slow service.
llm_request_duration_seconds = Histogram(
    "llm_request_duration_seconds",
    "Duration of the model call itself",
    ["model"],
    buckets=(0.25, 0.5, 1, 2, 3, 5, 8, 13, 21, 34),
)

# Output tokens per second — the standard measure of generation throughput.
llm_tokens_per_second = Histogram(
    "llm_tokens_per_second",
    "Output token generation rate per request",
    ["model"],
    buckets=(1, 2, 5, 10, 20, 40, 80, 160),
)

# Saturation signal: how many model calls are in progress right now.
llm_requests_in_flight = Gauge(
    "llm_requests_in_flight",
    "Model requests currently being processed",
)

llm_cost_usd_total = Counter(
    "llm_cost_usd_total",
    "Estimated cumulative spend in USD",
    ["model"],
)

llm_errors_total = Counter(
    "llm_errors_total",
    "Failed model calls by error type",
    ["model", "error_type"],
)

# A guardrail intervention is not an error: the request succeeded and the
# policy did its job. Counting it separately keeps the error rate honest and
# makes a spike in blocked prompts (an attack, or a policy that is too strict)
# visible on its own.
llm_guardrail_interventions_total = Counter(
    "llm_guardrail_interventions_total",
    "Requests where a guardrail replaced the prompt or the answer",
    ["model"],
)

# ---------------------------------------------------------------------------
# RAG metrics. Retrieval adds two network hops before the model is even called,
# so each stage is timed separately — otherwise a slow answer is unattributable.
# ---------------------------------------------------------------------------

rag_embedding_duration_seconds = Histogram(
    "rag_embedding_duration_seconds",
    "Time to turn the question into a vector",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2),
)

rag_retrieval_duration_seconds = Histogram(
    "rag_retrieval_duration_seconds",
    "Time to search the vector store for nearest chunks",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1),
)

# Retrieval quality: if top scores trend down, the corpus no longer covers what
# users are asking — a drift signal you cannot see from latency alone.
rag_top_score = Histogram(
    "rag_top_score",
    "Similarity score of the best-matching chunk",
    buckets=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
)

rag_chunks_indexed_total = Counter(
    "rag_chunks_indexed_total",
    "Chunks written to the vector store since this process started",
)

# Questions the corpus could not answer. A rising rate is the clearest signal
# that the indexed documents no longer match what people are asking.
rag_low_confidence_total = Counter(
    "rag_low_confidence_total",
    "Questions refused because no chunk cleared the similarity threshold",
)

# Corpus size is a gauge, not a counter: the ingestion counter resets with the
# process while the stored corpus persists, so only a gauge read from the vector
# store reports what is actually retrievable.
rag_corpus_chunks = Gauge(
    "rag_corpus_chunks",
    "Chunks currently stored in the vector store",
)

# ---------------------------------------------------------------------------
# Claims triage metrics. Feature drift is computed offline by the drift job;
# the prediction distribution is cheap to watch live, and a shift in it is
# usually the first visible symptom of drift in the inputs.
# ---------------------------------------------------------------------------

claims_scoring_duration_seconds = Histogram(
    "claims_scoring_duration_seconds",
    "Round trip to the SageMaker endpoint, including cold starts",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20),
)

claims_needs_review_probability = Histogram(
    "claims_needs_review_probability",
    "Distribution of predicted probability that a claim needs review",
    buckets=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
)

claims_routed_total = Counter(
    "claims_routed_total",
    "Claims scored, by the route they were sent to",
    ["route"],
)

claims_scoring_errors_total = Counter(
    "claims_scoring_errors_total",
    "Failed scoring calls by error type",
    ["error_type"],
)

chat_model: llm.ChatModel = llm.build_chat_model()


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Cost of one call from the price table. Unknown models are treated as free."""
    input_price, output_price = MODEL_PRICING.get(model, (0.0, 0.0))
    return (prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000


def complete_with_metrics(prompt: str, model: str) -> tuple[llm.Completion, float, float, float]:
    """Call the model and record every LLM metric for the call.

    Returns the completion, the model latency, the generation rate and the
    estimated cost, so callers can log and return them.
    """
    # The gauge increments on entry and decrements on exit, even if the call
    # raises — so it can never leak and drift upward over time.
    with llm_requests_in_flight.track_inprogress():
        started = time.perf_counter()
        completion = chat_model.complete(prompt, model)
        duration = time.perf_counter() - started

    tokens_per_second = completion.completion_tokens / duration if duration > 0 else 0
    cost_usd = estimate_cost_usd(model, completion.prompt_tokens, completion.completion_tokens)

    llm_tokens_total.labels(type="prompt", model=model).inc(completion.prompt_tokens)
    llm_tokens_total.labels(type="completion", model=model).inc(completion.completion_tokens)
    llm_request_duration_seconds.labels(model=model).observe(duration)
    llm_tokens_per_second.labels(model=model).observe(tokens_per_second)
    llm_cost_usd_total.labels(model=model).inc(cost_usd)
    if completion.blocked:
        llm_guardrail_interventions_total.labels(model=model).inc()

    return completion, duration, tokens_per_second, cost_usd


def model_failure(exc: Exception, request_id: str, model: str, operation: str) -> HTTPException:
    """Count, log and translate a failed model request.

    Labelled by exception class so the dashboard distinguishes a timeout from
    a bad model name from a throttled account.
    """
    error_type = type(exc).__name__
    llm_errors_total.labels(model=model, error_type=error_type).inc()
    logging.error(
        f"request_id={request_id} model={model} status=error operation={operation} "
        f"error_type={error_type} error={exc}"
    )
    return HTTPException(status_code=500, detail=f"{operation} request failed")


def usage_of(completion: llm.Completion) -> dict:
    return {
        "prompt_tokens": completion.prompt_tokens,
        "completion_tokens": completion.completion_tokens,
        "total_tokens": completion.total_tokens,
    }


class GenerateRequest(BaseModel):
    prompt: str
    model: str = DEFAULT_MODEL


class Document(BaseModel):
    source: str
    text: str


class IngestRequest(BaseModel):
    documents: list[Document]


class AskRequest(BaseModel):
    question: str
    model: str = DEFAULT_MODEL
    top_k: int = 4


@app.get("/")
def read_root():
    return {"service": "inference-api", "status": "ok"}


@app.get("/health")
def health():
    """Liveness: the process is up. Deliberately checks no dependencies, so a
    vector store outage does not make Kubernetes restart healthy pods."""
    return {"status": "healthy"}


@app.get("/ready")
def ready():
    """Readiness: dependencies are reachable, so the pod should get traffic."""
    try:
        rag.qdrant.get_collections()
    except Exception as exc:
        logging.warning(f"status=not_ready dependency=qdrant error_type={type(exc).__name__}")
        return JSONResponse(
            status_code=503, content={"status": "not ready", "dependency": "qdrant"}
        )
    return {"status": "ready"}


@app.post("/generate")
def generate_text(payload: GenerateRequest):
    request_id = str(uuid.uuid4())
    model = payload.model

    try:
        completion, duration, tokens_per_second, cost_usd = complete_with_metrics(
            payload.prompt, model
        )

        logging.info(
            f"request_id={request_id} model={model} status=success "
            f"prompt_tokens={completion.prompt_tokens} "
            f"completion_tokens={completion.completion_tokens} "
            f"total_tokens={completion.total_tokens} model_latency={duration:.3f}s "
            f"tokens_per_second={tokens_per_second:.1f} cost_usd={cost_usd:.6f} "
            f"guardrail_blocked={completion.blocked}"
        )

        return {
            "response": completion.text,
            "request_id": request_id,
            "model": model,
            "blocked": completion.blocked,
            "usage": usage_of(completion),
            "latency_seconds": round(duration, 3),
            "tokens_per_second": round(tokens_per_second, 1),
            "estimated_cost_usd": round(cost_usd, 6),
        }

    except Exception as exc:
        raise model_failure(exc, request_id, model, "generate") from exc


@app.post("/ingest")
def ingest_documents(payload: IngestRequest):
    """Chunk, embed and store documents so they can be retrieved later."""
    started = time.perf_counter()
    try:
        result = rag.index_documents([d.model_dump() for d in payload.documents])
        rag_chunks_indexed_total.inc(result.get("chunks_indexed", 0))
        rag_corpus_chunks.set(rag.corpus_size())
        elapsed = time.perf_counter() - started
        logging.info(
            f"status=success operation=ingest documents={len(payload.documents)} "
            f"chunks={result.get('chunks_indexed')} duration={elapsed:.3f}s"
        )
        return result
    except Exception as exc:
        logging.error(f"status=error operation=ingest error_type={type(exc).__name__} error={exc}")
        raise HTTPException(status_code=500, detail="ingestion failed") from exc


@app.post("/ask")
def ask(payload: AskRequest):
    """Answer a question grounded in the indexed documents.

    Three timed stages: embed the question, search the vector store, then
    generate. Timing them separately is what makes a slow answer diagnosable.
    """
    request_id = str(uuid.uuid4())
    model = payload.model

    try:
        # Stage 1 + 2 — embed the question and find the nearest chunks.
        embed_start = time.perf_counter()
        query_vector = rag.embed_texts([payload.question])[0]
        search_start = time.perf_counter()
        chunks = rag.search(query_vector, payload.top_k)
        search_end = time.perf_counter()

        rag_embedding_duration_seconds.observe(search_start - embed_start)
        rag_retrieval_duration_seconds.observe(search_end - search_start)
        retrieval_duration = search_end - embed_start
        if chunks:
            rag_top_score.observe(chunks[0]["score"])

        # Refuse before spending a model call. Retrieval already answered the
        # question "is this in the corpus at all?" — generating anyway wastes
        # tokens and lets the model improvise from weakly-related text.
        if not chunks or chunks[0]["score"] < rag.MIN_SCORE:
            rag_low_confidence_total.inc()
            top = chunks[0]["score"] if chunks else 0.0
            logging.info(
                f"request_id={request_id} model={model} status=refused operation=ask "
                f"top_score={top} threshold={rag.MIN_SCORE} "
                f"retrieval_latency={retrieval_duration:.3f}s"
            )
            return {
                "answer": "The indexed documents do not contain an answer to that question.",
                "request_id": request_id,
                "model": model,
                "refused": True,
                "sources": [],
                "timings": {
                    "retrieval_seconds": round(retrieval_duration, 3),
                    "generation_seconds": 0.0,
                },
                "usage": usage_of(llm.Completion(text="", prompt_tokens=0, completion_tokens=0)),
            }

        # Stage 3 — generate an answer constrained to the retrieved context.
        prompt = rag.build_prompt(payload.question, chunks)
        completion, duration, _, _ = complete_with_metrics(prompt, model)

        logging.info(
            f"request_id={request_id} model={model} status=success operation=ask "
            f"chunks_retrieved={len(chunks)} top_score={chunks[0]['score']} "
            f"retrieval_latency={retrieval_duration:.3f}s model_latency={duration:.3f}s "
            f"prompt_tokens={completion.prompt_tokens} "
            f"completion_tokens={completion.completion_tokens} "
            f"guardrail_blocked={completion.blocked}"
        )

        return {
            "answer": completion.text,
            "request_id": request_id,
            "model": model,
            "refused": False,
            "blocked": completion.blocked,
            # Returning the sources is what makes a RAG answer auditable —
            # the caller can verify the claim against the cited passage.
            "sources": [{"source": c["source"], "score": c["score"]} for c in chunks],
            "timings": {
                "retrieval_seconds": round(retrieval_duration, 3),
                "generation_seconds": round(duration, 3),
            },
            "usage": usage_of(completion),
        }

    except Exception as exc:
        raise model_failure(exc, request_id, model, "ask") from exc


@app.post("/claims/score")
def score_claim(payload: claims.ClaimFeatures):
    """Score a claim and route it to the fast track or to specialist review."""
    if not claims.is_configured():
        raise HTTPException(status_code=503, detail="claims scoring is not configured")

    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    try:
        probability = claims.score(payload)
    except Exception as exc:
        error_type = type(exc).__name__
        claims_scoring_errors_total.labels(error_type=error_type).inc()
        logging.error(
            f"request_id={request_id} status=error operation=claims_score "
            f"error_type={error_type} error={exc}"
        )
        raise HTTPException(status_code=502, detail="claims scoring failed") from exc

    duration = time.perf_counter() - started
    route = claims.route_for(probability)

    claims_scoring_duration_seconds.observe(duration)
    claims_needs_review_probability.observe(probability)
    claims_routed_total.labels(route=route).inc()
    claims.log_inference(request_id, payload, probability)

    return {
        "request_id": request_id,
        "needs_review_probability": round(probability, 4),
        "route": route,
        "latency_seconds": round(duration, 3),
    }
