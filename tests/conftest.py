import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# The API test-client must never touch the live demo database.
os.environ.setdefault("LEDGERLY_RUNTIME_DIR", tempfile.mkdtemp(prefix="ledgerly-test-runtime-"))
os.environ.pop("ANTHROPIC_API_KEY", None)

from app.config import SAMPLES_DIR  # noqa: E402
from app.db import Store  # noqa: E402
from app.pipeline.runner import process  # noqa: E402

MANIFEST = json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
SAMPLE = {m["id"]: SAMPLES_DIR / m["file"] for m in MANIFEST}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    s.set_policy({"demo_pacing_ms": 0, "ai_engine": "local"})
    yield s
    s.close()


def run_file(store: Store, path: Path) -> dict:
    run_id = store.create_run(source="test", filename=path.name, file_path=str(path))
    return process(store, run_id, str(path), path.name)


def run_sample(store: Store, sample_id: str) -> dict:
    return run_file(store, SAMPLE[sample_id])


def failing(result: dict) -> set[str]:
    return {c["id"] for c in result["checks"] if c["status"] == "fail"}
