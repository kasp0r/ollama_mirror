from __future__ import annotations

from pathlib import Path

import pytest

from ollama_mirror.references import blob_filename, parse_model_ref


def test_parse_official_model() -> None:
    ref = parse_model_ref("qwen3")
    assert ref.host == "registry.ollama.ai"
    assert ref.namespace == "library"
    assert ref.model == "qwen3"
    assert ref.tag == "latest"
    assert ref.display_name == "qwen3:latest"


def test_parse_tag_and_namespace() -> None:
    assert parse_model_ref("qwen3:4b").tag == "4b"
    ref = parse_model_ref("user/model:q4_K_M")
    assert ref.namespace == "user"
    assert ref.model == "model"
    assert ref.tag == "q4_K_M"
    assert ref.display_name == "user/model:q4_K_M"


def test_parse_fully_qualified() -> None:
    ref = parse_model_ref("registry.ollama.ai/library/qwen3:4b")
    assert ref.host == "registry.ollama.ai"
    assert ref.namespace == "library"
    assert ref.model == "qwen3"
    assert ref.tag == "4b"


def test_parse_custom_registry_with_port() -> None:
    ref = parse_model_ref("localhost:5000/team/model:latest")
    assert ref.host == "localhost:5000"
    assert ref.namespace == "team"
    assert ref.model == "model"


def test_parse_manifest_digest() -> None:
    digest = "sha256:" + "a" * 64
    ref = parse_model_ref(f"qwen3@{digest}")
    assert ref.digest == digest
    assert ref.manifest_reference == digest
    assert ref.key.endswith(f"@{digest}")
    assert ref.manifest_path(Path("/tmp/manifests")).name == f"latest@sha256-{'a' * 64}.json"


@pytest.mark.parametrize("value", ["", "../bad", "a//b", "bad name"])
def test_invalid_references(value: str) -> None:
    with pytest.raises(ValueError):
        parse_model_ref(value)


def test_blob_filename() -> None:
    digest = "sha256:" + "b" * 64
    assert blob_filename(digest) == "sha256-" + "b" * 64
    with pytest.raises(ValueError):
        blob_filename("sha256:short")
