"""Shared, read-only H4 input for client acceptance tests."""
from pathlib import Path

import pytest

from pavement_knowledge.agent_client.workspace import Workspace

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def ws():
    if not list((ROOT / "databases/agent/h4_versions").glob("*.json")):
        pytest.skip("requires a registered local H4 plan")
    return Workspace(ROOT)
