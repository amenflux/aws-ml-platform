"""The Bedrock backend against the real boto3 client, stubbed at the wire.

botocore's Stubber validates every request against the service's API model,
so a misspelt parameter or a wrong shape fails here rather than in AWS.
"""

import io
import json

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app import llm

NOVA_LITE = "eu.amazon.nova-lite-v1:0"


@pytest.fixture
def runtime():
    client = boto3.client("bedrock-runtime", region_name="eu-central-1")
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


def converse_response(text: str, stop_reason: str = "end_turn") -> dict:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": stop_reason,
        "usage": {"inputTokens": 12, "outputTokens": 4, "totalTokens": 16},
        "metrics": {"latencyMs": 250},
    }


def test_converse_maps_answer_and_token_usage(runtime):
    client, stubber = runtime
    stubber.add_response(
        "converse",
        converse_response("Pods run containers."),
        {
            "modelId": NOVA_LITE,
            "messages": [{"role": "user", "content": [{"text": "What is a pod?"}]}],
            "inferenceConfig": {"maxTokens": 256},
        },
    )

    completion = llm.BedrockChat(client, max_tokens=256).complete("What is a pod?", NOVA_LITE)

    assert completion == llm.Completion(
        "Pods run containers.", prompt_tokens=12, completion_tokens=4
    )


def test_guardrail_is_sent_with_the_request_and_interventions_are_flagged(runtime):
    client, stubber = runtime
    stubber.add_response(
        "converse",
        converse_response("This request was blocked.", stop_reason="guardrail_intervened"),
        {
            "modelId": NOVA_LITE,
            "messages": [{"role": "user", "content": [{"text": "my IBAN is ..."}]}],
            "inferenceConfig": {"maxTokens": 512},
            "guardrailConfig": {"guardrailIdentifier": "gr-123", "guardrailVersion": "1"},
        },
    )

    completion = llm.BedrockChat(client, guardrail_id="gr-123", guardrail_version="1").complete(
        "my IBAN is ...", NOVA_LITE
    )

    assert completion.blocked is True


def test_titan_embeddings_request_normalised_vectors_of_the_configured_size(runtime):
    client, stubber = runtime
    payload = json.dumps({"embedding": [0.6, 0.8], "inputTextTokenCount": 3}).encode()
    stubber.add_response(
        "invoke_model",
        {
            "body": StreamingBody(io.BytesIO(payload), len(payload)),
            "contentType": "application/json",
        },
        {
            "modelId": "amazon.titan-embed-text-v2:0",
            "contentType": "application/json",
            "accept": "application/json",
            "body": json.dumps({"inputText": "hello", "dimensions": 256, "normalize": True}),
        },
    )

    vectors = llm.BedrockEmbedder(client, "amazon.titan-embed-text-v2:0", dimensions=256).embed(
        ["hello"]
    )

    assert vectors == [[0.6, 0.8]]


def test_provider_is_selected_by_configuration(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("BEDROCK_GUARDRAIL_ID", "gr-123")
    assert isinstance(llm.build_chat_model(), llm.BedrockChat)
    assert isinstance(llm.build_embedder(), llm.BedrockEmbedder)

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert isinstance(llm.build_chat_model(), llm.OpenAICompatibleChat)

    monkeypatch.setenv("LLM_PROVIDER", "something-else")
    with pytest.raises(ValueError, match="unknown LLM_PROVIDER"):
        llm.build_chat_model()


class EchoRuntime:
    """Answers each embedding call with a vector derived from its input, from
    many threads at once, so ordering mistakes show up as mismatched vectors."""

    def invoke_model(self, **request):
        text = json.loads(request["body"])["inputText"]
        payload = json.dumps({"embedding": [float(len(text))]}).encode()
        return {"body": StreamingBody(io.BytesIO(payload), len(payload))}


def test_batch_embedding_runs_in_parallel_but_keeps_chunk_order():
    texts = ["a" * n for n in range(1, 41)]

    vectors = llm.BedrockEmbedder(EchoRuntime(), "amazon.titan-embed-text-v2:0").embed(texts)

    assert vectors == [[float(n)] for n in range(1, 41)]
