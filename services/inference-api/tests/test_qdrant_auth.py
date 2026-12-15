"""The Qdrant API key reaches the client from a mounted Secret file (ADR 7)."""

from app import rag


def test_api_key_is_read_from_the_mounted_file(tmp_path, monkeypatch):
    key_file = tmp_path / "api-key"
    key_file.write_text("key-from-secrets-manager\n", encoding="utf-8")
    monkeypatch.setenv("QDRANT_API_KEY_FILE", str(key_file))

    assert rag.qdrant_api_key() == "key-from-secrets-manager"


def test_without_a_key_file_the_client_connects_without_a_key(monkeypatch):
    monkeypatch.delenv("QDRANT_API_KEY_FILE", raising=False)

    assert rag.qdrant_api_key() is None


def test_an_empty_key_file_counts_as_no_key(tmp_path, monkeypatch):
    key_file = tmp_path / "api-key"
    key_file.write_text("\n", encoding="utf-8")
    monkeypatch.setenv("QDRANT_API_KEY_FILE", str(key_file))

    assert rag.qdrant_api_key() is None
