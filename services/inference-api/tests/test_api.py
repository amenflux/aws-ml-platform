from qdrant_client import QdrantClient

from app import llm, rag
from tests.conftest import metric

NOVA_LITE = "eu.amazon.nova-lite-v1:0"

DOCUMENTS = [
    {
        "source": "kubernetes.md",
        "text": "A Kubernetes deployment keeps the desired number of pod replicas running.",
    },
    {
        "source": "terraform.md",
        "text": "Terraform state lives in an S3 bucket with a lock file to stop concurrent writes.",
    },
]


def test_liveness_and_readiness(client):
    assert client.get("/health").json() == {"status": "healthy"}
    assert client.get("/ready").json() == {"status": "ready"}


def test_readiness_fails_when_the_vector_store_is_unreachable(client, monkeypatch):
    # Port 1 refuses connections immediately: a real network failure, not a mock.
    monkeypatch.setattr(rag, "qdrant", QdrantClient(url="http://127.0.0.1:1", timeout=1))

    response = client.get("/ready")

    assert response.status_code == 503
    # Liveness must not depend on the store, or an outage would restart every pod.
    assert client.get("/health").status_code == 200


def test_generate_returns_usage_latency_and_cost(client, chat):
    response = client.post("/generate", json={"prompt": "hello", "model": NOVA_LITE})

    body = response.json()
    assert response.status_code == 200
    assert body["response"] == "scripted answer"
    assert body["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert body["estimated_cost_usd"] == round((10 * 0.06 + 5 * 0.24) / 1_000_000, 6)
    assert body["blocked"] is False


def test_guardrail_intervention_is_counted_but_is_not_an_error(client, chat):
    chat.next_completion = llm.Completion(
        text="Sorry, I can't help with that.", prompt_tokens=8, completion_tokens=0, blocked=True
    )
    blocked_before = metric("llm_guardrail_interventions_total", model=NOVA_LITE)

    response = client.post(
        "/generate", json={"prompt": "my card is 4111 1111 1111 1111", "model": NOVA_LITE}
    )

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert metric("llm_guardrail_interventions_total", model=NOVA_LITE) == blocked_before + 1


def test_model_failure_returns_500_and_is_labelled_by_error_type(client, chat):
    chat.error = TimeoutError("model server timed out")
    errors_before = metric("llm_errors_total", model=NOVA_LITE, error_type="TimeoutError")

    response = client.post("/generate", json={"prompt": "hello", "model": NOVA_LITE})

    assert response.status_code == 500
    assert (
        metric("llm_errors_total", model=NOVA_LITE, error_type="TimeoutError") == errors_before + 1
    )
    # The in-flight gauge must come back down even though the call raised.
    assert metric("llm_requests_in_flight") == 0


def test_ask_answers_from_the_corpus_and_cites_sources(client, chat):
    ingest = client.post("/ingest", json={"documents": DOCUMENTS})
    assert ingest.json()["chunks_indexed"] == 2
    assert metric("rag_corpus_chunks") == 2

    response = client.post("/ask", json={"question": "Where is terraform state and its lock kept?"})

    body = response.json()
    assert response.status_code == 200
    assert body["refused"] is False
    assert body["sources"][0]["source"] == "terraform.md"
    # The retrieved passage, not just the question, reached the model.
    assert "S3 bucket with a lock file" in chat.prompts[-1]


def test_ask_refuses_without_calling_the_model_when_nothing_matches(client, chat):
    client.post("/ingest", json={"documents": DOCUMENTS})
    refusals_before = metric("rag_low_confidence_total")

    response = client.post("/ask", json={"question": "Who won the Champions League in 2011?"})

    body = response.json()
    assert body["refused"] is True
    assert body["usage"]["total_tokens"] == 0
    assert chat.prompts == []
    assert metric("rag_low_confidence_total") == refusals_before + 1


def test_metrics_endpoint_exposes_platform_metrics(client):
    text = client.get("/metrics").text

    for name in (
        "llm_request_duration_seconds",
        "rag_top_score",
        "claims_scoring_duration_seconds",
    ):
        assert name in text
