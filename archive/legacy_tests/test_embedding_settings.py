import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from qdrant_client import models

from pavement_knowledge.config import load_config, load_retrieval_settings
from pavement_knowledge.retrieval import text


def test_model_paths_from_project_env(tmp_path, monkeypatch):
    for key in ("PK_EMBEDDING_PATH", "PK_EMBEDDING_PYTHON", "PK_RETRIEVAL_INDEX_DIR"):
        monkeypatch.delenv(key, raising=False)
    project = tmp_path / "project"
    (project / "configs").mkdir(parents=True)
    (project / "configs/retrieval_weights.yaml").write_text(
        "embedding: {model: fallback, python: python, batch_size: 8}\n", "utf8"
    )
    (project / ".env").write_text(
        'PK_EMBEDDING_PATH="~/My Models/bge-m3"\n'
        'PK_EMBEDDING_PYTHON="runtime with spaces/bin/python"\n'
        'PK_RETRIEVAL_INDEX_DIR="local data/index"\n',
        "utf8",
    )
    monkeypatch.chdir(tmp_path)
    settings = load_retrieval_settings(project)["embedding"]
    assert settings == {
        "model": str(Path.home() / "My Models/bge-m3"),
        "python": str(project / "runtime with spaces/bin/python"),
        "batch_size": 8,
    }
    assert load_config(root=project).paths.retrieval_index_dir == "local data/index"
    monkeypatch.setenv("PK_EMBEDDING_PATH", "models/new-bge-m3")
    monkeypatch.setenv("PK_EMBEDDING_PYTHON", "python3")
    settings = load_retrieval_settings(project)["embedding"]
    assert settings["model"] == str(project / "models/new-bge-m3")
    assert settings["python"] == "python3"


@pytest.mark.parametrize("legacy_manifest", [False, True])
def test_index_survives_model_and_python_relocation(
    tmp_path, monkeypatch, legacy_manifest
):
    processed = tmp_path / "processed"
    processed.mkdir()
    for filename, records in {
        "clauses": [{"id": "clause", "clean_text": "Synthetic clause"}],
        "standards": [],
        "maintenance_cases": [
            {"retrospective_pre_state_features": {"pre_pavement_type": "asphalt"}}
        ],
    }.items():
        (processed / f"{filename}.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records), "utf8"
        )

    original_model = tmp_path / "old model"
    original_model.mkdir()
    (original_model / "pytorch_model.bin").write_bytes(b"test weights")
    config = {
        "version": "test",
        "text": {"chunk_chars": 180, "overlap_chars": 24},
        "embedding": {
            "python": "old-python",
            "model": str(original_model),
            "batch_size": 8,
            "max_tokens": 256,
        },
    }
    encoder_calls = []

    def encode_for_test(records, settings):
        encoder_calls.append(settings["python"])
        return np.ones((len(records), 2), dtype=np.float32)

    monkeypatch.setattr(text, "encode", encode_for_test)
    directory = tmp_path / "index"
    first = text.TextIndex(processed, directory, config, build=True)
    name = first.name
    manifest_file = directory / "manifest.json"
    if legacy_manifest:
        manifest = json.loads(manifest_file.read_text("utf8"))
        manifest["embedding"] |= {
            "python": "D:/venv/python.exe", "model": "D:/models/bge-m3"
        }
        manifest_file.write_text(json.dumps(manifest, indent=2), "utf8")
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        name = f"clauses_{digest[:16]}"
        first.db.create_collection(
            name, vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE)
        )
        first.db.upload_collection(
            name, vectors=[[1.0, 1.0]], ids=[0], payload=[{"clause": "clause"}]
        )
    first.db.close()
    before = manifest_file.read_bytes()

    moved = original_model.rename(tmp_path / "new model")
    config["embedding"] |= {"python": "new-python", "model": str(moved)}
    for build in (False, True):
        index = text.TextIndex(processed, directory, config, build=build)
        assert index.name == name
        assert "asphalt" in index.semantic
        index.db.close()
    assert encoder_calls == ["old-python"]
    assert manifest_file.read_bytes() == before

    (moved / "pytorch_model.bin").write_bytes(b"different weights")
    with pytest.raises(ValueError, match="Rebuild P7 index"):
        text.TextIndex(processed, directory, config)
