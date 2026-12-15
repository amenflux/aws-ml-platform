import itertools

from app import rag


def test_chunks_respect_the_window_and_carry_overlap():
    paragraphs = [f"Paragraph {i} " + "word " * 30 for i in range(6)]
    text = "\n\n".join(paragraphs)

    chunks = rag.chunk_text(text, size=300, overlap=40)

    assert len(chunks) > 1
    # Each chunk after the first opens with text carried over from the one before.
    for previous, current in itertools.pairwise(chunks):
        assert current[:15] in previous


def test_short_text_is_a_single_chunk():
    assert rag.chunk_text("one paragraph only", size=800, overlap=150) == ["one paragraph only"]


def test_prompt_grounds_the_model_in_cited_context():
    prompt = rag.build_prompt(
        "What keeps pods running?",
        [{"source": "kubernetes.md", "text": "A deployment keeps replicas running.", "score": 0.9}],
    )

    assert "using only the context below" in prompt
    assert "[Source: kubernetes.md]" in prompt
    assert prompt.rstrip().endswith("Answer:")
