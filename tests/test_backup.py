from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
import respx
from helpers import MODEL, digest, manifest, mock_registry

from ollama_mirror.config import Settings
from ollama_mirror.mirror import MirrorError, MirrorStore
from ollama_mirror.references import blob_filename, parse_model_ref
from ollama_mirror.registry import RegistryClient


async def _seed_source(settings: Settings) -> tuple[MirrorStore, object]:
    manifest_bytes, blobs, _ = manifest()
    mock_registry(manifest_bytes, blobs)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    store = MirrorStore(settings)
    async with RegistryClient(settings) as registry:
        await store.pull(ref, registry)
    return store, ref


@respx.mock
@pytest.mark.asyncio
async def test_backup_restore_and_copy(settings: Settings, tmp_path: Path) -> None:
    source, ref = await _seed_source(settings)
    archive = tmp_path / "models.tar"
    assert source.backup(archive, [ref], verify=True) == archive

    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
        metadata = json.loads(tar.extractfile("backup.json").read())
        inventory = {item["path"]: item for item in metadata["files"]}
        index_bytes = tar.extractfile("index.json").read()
    assert "backup.json" in names
    assert "index.json" in names
    assert "manifests/registry.test/library/qwen3/4b.json" in names
    assert f"blobs/{blob_filename(digest(MODEL))}" in names
    assert not any("cache" in name or name.endswith(".part") for name in names)
    assert inventory["index.json"]["size"] == len(index_bytes)
    assert inventory["index.json"]["sha256"] == hashlib.sha256(index_bytes).hexdigest()
    assert inventory[f"blobs/{blob_filename(digest(MODEL))}"]["sha256"] == digest(MODEL).removeprefix(
        "sha256:"
    )

    target_settings = settings.model_copy(update={"mirror_dir": tmp_path / "target"})
    target_settings.ensure_directories()
    target = MirrorStore(target_settings)

    results = target.restore(archive)
    assert [item.status for item in results] == ["restored"]
    assert target.get(ref) is not None
    assert target.verify()[0].ok

    # Restoring the same content again is a no-op.
    assert target.restore(archive)[0].status == "skipped"

    # If the same content is damaged locally, restore repairs it without
    # requiring --force.
    (target.settings.blobs_dir / blob_filename(digest(MODEL))).unlink()
    assert target.restore(archive)[0].status == "replaced"
    assert target.verify()[0].ok

    copy_settings = settings.model_copy(update={"mirror_dir": tmp_path / "copy"})
    copy_settings.ensure_directories()
    copied = MirrorStore(copy_settings)
    results = copied.copy_from(settings.mirror_dir, [ref])
    assert [item.status for item in results] == ["copied"]
    assert copied.verify()[0].ok


@respx.mock
@pytest.mark.asyncio
async def test_backup_missing_blob(settings: Settings, tmp_path: Path) -> None:
    source, ref = await _seed_source(settings)
    (settings.blobs_dir / blob_filename(digest(MODEL))).unlink()
    with pytest.raises(MirrorError, match="missing"):
        source.backup(tmp_path / "broken.tar", [ref])


def test_restore_rejects_path_traversal(settings: Settings, tmp_path: Path) -> None:
    archive = tmp_path / "evil.tar"
    data = b"malicious"
    with tarfile.open(archive, "w") as tar:
        info = tarfile.TarInfo("../evil.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(MirrorError, match="Unsafe path"):
        MirrorStore(settings).restore(archive)


@respx.mock
@pytest.mark.asyncio
async def test_restore_detects_corrupt_blob(settings: Settings, tmp_path: Path) -> None:
    source, ref = await _seed_source(settings)
    archive = tmp_path / "models.tar"
    source.backup(archive, [ref])
    tampered = tmp_path / "tampered.tar"
    model_blob = f"blobs/{blob_filename(digest(MODEL))}"

    with tarfile.open(archive) as src, tarfile.open(tampered, "w") as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read() if member.isfile() else b""
            if member.name == model_blob:
                data = b"corrupted"
                member.size = len(data)
            dst.addfile(member, io.BytesIO(data) if member.isfile() else None)

    target_settings = settings.model_copy(update={"mirror_dir": tmp_path / "target"})
    target_settings.ensure_directories()
    with pytest.raises(MirrorError, match="mismatch"):
        MirrorStore(target_settings).restore(tampered)


@respx.mock
@pytest.mark.asyncio
async def test_import_from_shared_mirror(settings: Settings, tmp_path: Path) -> None:
    source, ref = await _seed_source(settings)
    target_settings = settings.model_copy(update={"mirror_dir": tmp_path / "target"})
    target_settings.ensure_directories()

    respx.post("http://ollama.test/api/show").respond(404, json={"error": "not found"})
    respx.head(url__regex=r"http://ollama\.test/api/blobs/.*").respond(200)
    respx.post("http://ollama.test/api/create").respond(200, content=b'{"status":"success"}\n')

    from ollama_mirror.service import MirrorService

    service = MirrorService(target_settings)
    result = await service.import_to_ollama([ref], source_mirror=settings.mirror_dir)
    assert [item.model_dump() for item in result] == [
        {
            "target": "default",
            "status": "created",
            "model": "qwen3:4b",
            "error": None,
        }
    ]
    assert source.verify()[0].ok


@respx.mock
@pytest.mark.asyncio
async def test_backup_output_protects_internal_paths(settings: Settings) -> None:
    source, _ = await _seed_source(settings)
    with pytest.raises(MirrorError, match="internal"):
        source.backup(settings.blobs_dir / "backup.tar")
    with pytest.raises(MirrorError, match="internal"):
        source.backup(settings.state_dir / "backup.tar")
    with pytest.raises(MirrorError, match="metadata"):
        source.backup(settings.index_file)
    # A new archive next to the index is allowed.
    assert source.backup(settings.mirror_dir / "backup.tar").is_file()


@respx.mock
@pytest.mark.asyncio
async def test_backup_overwrite_requires_force(settings: Settings, tmp_path: Path) -> None:
    source, ref = await _seed_source(settings)
    archive = tmp_path / "models.tar"
    source.backup(archive, [ref])
    original = archive.read_bytes()

    # Without force, an existing archive must not be overwritten.
    with pytest.raises(MirrorError, match="already exists"):
        source.backup(archive, [ref])
    assert archive.read_bytes() == original

    # With force, the archive is replaced.
    assert source.backup(archive, [ref], force=True) == archive


def test_copy_from_requires_mirror_directory(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(MirrorError, match="not an ollama-mirror"):
        MirrorStore(settings).copy_from(tmp_path)


@respx.mock
@pytest.mark.asyncio
async def test_import_detects_corrupt_manifest(settings: Settings) -> None:
    source, ref = await _seed_source(settings)
    entry = source.get(ref)
    assert entry is not None
    source._entry_manifest_path(entry).write_bytes(b"{}")

    from ollama_mirror.ollama import OllamaClient

    async with OllamaClient(settings) as client:
        with pytest.raises(MirrorError, match="corrupt"):
            await source.import_model(ref, client, force=True)


@respx.mock
@pytest.mark.asyncio
async def test_restore_detects_tampered_index(settings: Settings, tmp_path: Path) -> None:
    source, ref = await _seed_source(settings)
    archive = tmp_path / "models.tar"
    source.backup(archive, [ref])
    tampered = tmp_path / "tampered-index.tar"

    with tarfile.open(archive) as src, tarfile.open(tampered, "w") as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read() if member.isfile() else b""
            if member.name == "index.json":
                data = data.replace(b'"qwen3"', b'"tampered"')
                member.size = len(data)
            dst.addfile(member, io.BytesIO(data) if member.isfile() else None)

    target_settings = settings.model_copy(update={"mirror_dir": tmp_path / "target"})
    target_settings.ensure_directories()
    with pytest.raises(MirrorError, match=r"index\.json"):
        MirrorStore(target_settings).restore(tampered)
