from hashlib import sha256
from xml.etree import ElementTree

import pytest

from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState
from pavement_knowledge.agent_v6.status_bar import refresh, render_status


def put(store, session, scope, *, turn, kind="forecast", status="complete", rows=None, metrics=None):
    return store.put(session, turn=turn, position=0, tool_name=kind,
                    artifact_kind=kind, status=status,
                    knowledge_kind="model_prediction" if kind == "forecast" else "observed_summary",
                    project_id="p", data_version="v1", parameter_version="params",
                    scope=scope, rows=rows if rows is not None else [{"x": turn}],
                    metrics=metrics if metrics is not None else {"valid_values": 1, "horizon_years": 5})


def test_append_only_integrity_pagination_and_scope_superseded(tmp_path):
    store = ArtifactStore(tmp_path / "state")
    first_scope = ScopeBinding(route="G1")
    second_scope = ScopeBinding(all_segments=True)
    rows = [{"year": y, "value": y} for y in range(2020, 2025)]
    old = put(store, "s", first_scope, turn=1, rows=rows)
    page, total = store.page("s", old.artifact_id, offset=1, limit=2, sort_by="year")
    assert total == 5 and page == rows[1:3]
    assert store.read("s", old.artifact_id) == rows
    path = store.path.parent / old.storage_path
    blob = path.read_bytes()
    assert sha256(blob).hexdigest() == old.content_sha256
    assert store.page("s", old.artifact_id, filters={"year": 2022}) == ([rows[2]], 1)
    assert first_scope.merge(inherited_from_turn=1).digest == old.scope_digest != second_scope.digest
    state = SessionState(session_id="s", project_id="p", data_version="v1", parameter_version="params",
                         turn=2, active_scope=second_scope, required=["forecast"])
    refresh(state, store.list("s"))
    assert state.missing_deliverables == ["forecast"] and not state.artifact_ledger[0].deliverable
    new = put(store, "s", second_scope, turn=2, rows=[{"x": 2}])
    state = refresh(state, store.list("s"))
    ledger = {item.artifact_id: item for item in state.artifact_ledger}
    assert ledger[new.artifact_id].scope_match and ledger[new.artifact_id].deliverable
    assert not ledger[old.artifact_id].scope_match
    assert ledger[old.artifact_id].status == "superseded"
    assert state.missing_deliverables == []
    assert store.meta("s", old.artifact_id) == old and path.read_bytes() == blob
    with pytest.raises(ValueError):
        store.read("unrelated", old.artifact_id)
    path.write_bytes(blob + b" ")
    with pytest.raises(ValueError, match="SHA-256"):
        store.read("s", old.artifact_id)


def test_status_bar_is_deterministic_and_bounded(tmp_path):
    store = ArtifactStore(tmp_path / "state")
    scope = ScopeBinding(route="G1", direction="上行", lane="1", as_of_year=2025)
    artifact = put(store, "s", scope, turn=1)
    state = SessionState(session_id="s", project_id="p", data_version="v1", parameter_version="params",
                         turn=1, active_scope=scope, loaded_skills=["data_inventory_audit"],
                         required=["forecast"], step=2, tool_calls=3)
    refresh(state, [artifact])
    first, second = render_status(state), render_status(state)
    assert first == second
    assert ElementTree.fromstring(first).tag == "agent_status"
    assert len(first.encode("utf-8")) <= 220
    assert artifact.artifact_id in first
    assert "step=2/8" in first and "calls=3/12" in first
