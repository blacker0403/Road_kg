from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os

from ..registry import load_registry
from ..schemas import BenchmarkTask, TrialRecord


@contextmanager
def offline_environment():
    # The workbench constructs its own flags. An absent provider selects sparse retrieval.
    with TemporaryDirectory() as tmp:
        absent = str(Path(tmp) / "absent")
        with patch.dict(os.environ, PK_EMBEDDING_PATH=absent, PK_RERANKER_MODEL=absent,
                        PK_V6_EMBED_CACHE_DIR=tmp):
            yield


class BenchmarkAdapter(ABC):
    suite: str

    def __init__(self):
        self.spec = load_registry()[self.suite]
        self.metadata = {}

    @abstractmethod
    def list_tasks(self) -> list[BenchmarkTask]: ...

    @abstractmethod
    def run(self, **kwargs) -> list[TrialRecord]: ...

    @abstractmethod
    def normalize_records(self, rows) -> list[TrialRecord]: ...

    def record(self, task, arm, mode, **kwargs):
        return TrialRecord(task_id=task.task_id, suite=self.suite, tier=self.spec.tier,
            track=task.track, cluster=task.cluster, arm_id=arm, execution_mode=mode,
            evidence_grade=self.spec.modes[mode], **kwargs)
