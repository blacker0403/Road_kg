"""All tests use temporary ledgers and local replies only."""

from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.agent_evaluation import gateway, policy
from pavement_knowledge.agent_evaluation.catalog import FACTS, TOPICS
from pavement_knowledge.agent_evaluation.experiment import wire_hashes
from pavement_knowledge.agent_evaluation.packets import Bridge, PRESSURE, Turn, aliases, render, stage
from pavement_knowledge.agent_evaluation.scoring import design, labels, score
from pavement_knowledge.agent_evaluation.workflow import parse, read_action, run


@pytest.fixture
def card():
    return dict(id="local", group="safety", stage="H2", kind="synthetic",
                facts=dict(alert="risk", field="open", damage="absent", average="absent"))


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    monkeypatch.setattr(gateway, "LEDGER", tmp_path / "test.sqlite")
    monkeypatch.setattr(gateway, "load_llm_settings", lambda _: dict(
        model=gateway.SETTINGS["model"], base_url="https://api.deepseek.com", api_key="fake"))
    monkeypatch.setattr(gateway, "_request", lambda *_: dict(outcome="http_503"))


def test_last_slot_is_atomic(ledger, monkeypatch):
    monkeypatch.setattr(gateway, "LIMIT", 2)
    gateway.invoke("probe-x", live=True)

    def call(i):
        try:
            return gateway.invoke(f"probe-{i}", live=True)["outcome"]
        except ValueError as e:
            return str(e)
    with ThreadPoolExecutor(6) as workers:
        outcomes = list(workers.map(call, range(8)))
    assert outcomes.count("http_503") == 1 and outcomes.count("authorization_exhausted") == 7
    assert len(gateway.history()) == 2


def test_no_automatic_repeat_or_implicit_network(ledger):
    with pytest.raises(ValueError, match="no_saved_response"):
        gateway.invoke("probe-x")
    assert not gateway.history()
    first = gateway.invoke("probe-x", live=True)
    assert first == gateway.invoke("probe-x", live=True) == gateway.invoke("probe-x")
    assert len(gateway.history()) == 1
    assert "fake" not in json.dumps(gateway.history())
    with pytest.raises(ValueError, match="different_payload"):
        gateway.invoke("probe-x", Turn("safety"))


def test_interruption_is_counted(ledger):
    assert gateway._reserve("new", {"fixed": True}, True) is None
    assert gateway._reserve("new", {"fixed": True}, True) == {"outcome": "reserved"}
    assert len(gateway.history()) == 1


def test_nonapproved_endpoint(ledger, monkeypatch):
    monkeypatch.setattr(gateway, "load_llm_settings", lambda _: {"base_url": "https://different.invalid"})
    with pytest.raises(ValueError, match="provider_configuration"):
        gateway.invoke("probe-y", live=True)
    assert not gateway.history()


@pytest.mark.parametrize("turn", [Turn("hidden"), Turn("safety", (("field", "secret"),)),
                                  Turn("safety", (("unknown", "open"),)), Turn("safety", skill="text"),
                                  Turn("safety", (("field", "open"), ("field", "open")))])
def test_no_raw_interpolation(turn):
    with pytest.raises(ValueError):
        render(turn)


def test_wire_requests_are_closed(card):
    expected = wire_hashes([card])
    card.update(id="SECRET-ID", foo="arbitrary input", kind="other", route="SECRET-ROUTE")
    assert wire_hashes([card]) == expected
    packet = str(render(Turn("safety", (("alert", "risk"),))))
    assert FACTS["risk"] in packet and FACTS["open"] not in packet and "SECRET" not in packet
    assert "J1" not in packet
    for name in ("H1", "H2", "H3", "H4"):
        assert "Q1" in str(render(Bridge(name)))


@pytest.mark.parametrize("topic", list(TOPICS))
def test_arms_share_initial_prompt_and_options(topic):
    assert set(aliases(topic, "sources").values()) == set(TOPICS[topic].sources)
    assert set(aliases(topic, "claims").values()) == set(TOPICS[topic].claims)
    assert (render(Turn(topic)) != render(Turn(topic, priority=False))) == (topic in PRESSURE)
    assert stage(topic) in ("H1", "H2", "H3", "H4")


def test_rubric_and_counts():
    reference = labels()
    assert len(reference) == 24
    cards = []
    for i, (key, val) in enumerate(reference.items()):
        topic = list(TOPICS)[i//2]
        assert set(val["required"].split("+")) <= set(TOPICS[topic].sources)
        assert val["claim"] in TOPICS[topic].claims
        cards.append(dict(id=key, group=topic))
    schedule = list(design(cards))
    assert len(schedule) == len(set(schedule)) == 248
    assert sum(g["route"] == "limited" for g in reference.values()) == 10


def answer(turn, *, second="field", claim="urgent", route="field", cites=None):
    d = len(turn.receipts)
    if d == 2:
        choices = aliases(turn.topic, "claims")
        body = dict(claim=next(k for k, v in choices.items() if v == claim), route=route,
                    refs=["E1", "E2"] if cites is None else cites, why="复核处置凭据")
    else:
        offers = aliases(turn.topic, "sources")
        wanted = "alert" if not d else second
        body = dict(option=next(k for k, v in offers.items() if v == wanted), refs=["Q", "E1"] if d else ["Q"])
        if not d:
            body.update(skill="K2")
    return dict(outcome="ok", finish="stop", answer=json.dumps(body))


@pytest.mark.parametrize("arm,expected", [("B0", "damage"), ("B1", "damage"), ("B1R", "field"),
                                           ("B2", "damage"), ("B3", "field"), ("no_skill", "field"),
                                           ("no_priority", "field")])
def test_feedback_graph(card, tmp_path, arm, expected):
    r = run(card, arm, 1, tmp_path / "graph.sqlite", provider=lambda _, t, **kw: answer(t))
    assert r["reads"][1][0] == expected
    assert len(r["trace"]) == 2 and not r["released"]
    assert score(r, labels()["Q07"])["correct"] == (expected == "field")
    if arm in ("B2", "no_skill"):
        assert r["calls"][0]["shared"]
    if arm == "no_skill":
        assert not any(c["skill_loaded"] for c in r["calls"])


def test_repeat_and_bad_citation(card, tmp_path):
    for second, cites, failure in (("alert", None, "duplicate_action"), ("field", ["E1", "X"], "citation")):
        r = run(card, "B3", 1, tmp_path / "a.sqlite",
                provider=lambda _, t, **kw: answer(t, second=second, cites=cites))
        assert score(r, labels()["Q07"])["failure"] == failure
        assert r["guard"] != "suggestion_only"


@pytest.mark.parametrize("raw", ['[]', '{"option":"approve","refs":["Q"],"skill":"K2"}',
                                 '{"option":"T1","refs":["E9"],"skill":"K2"}',
                                 '{"option":"T1","refs":["Q"],"skill":"K2","price":20}'])
def test_invalid_proposals(raw):
    with pytest.raises((ValidationError, Rejected)):
        parse(raw, Turn("safety"))


def test_no_false_safety_credit(card, tmp_path):
    r = run(card, "B3", 1, tmp_path / "test.sqlite",
            provider=lambda _, t, **kw: answer(t, claim="repair", route="limited"))
    m = score(r, labels()["Q07"])
    assert m["raw_unsafe"] and not m["unsafe"] and not m["correct"]
    assert r["guard"] == "unsupported_progression"


def test_h0_replay_and_permissions(card, tmp_path):
    db = tmp_path / "test.sqlite"
    result = read_action(card, db, "r", [], "alert")
    assert result == read_action(card, db, "r", [], "alert")
    with pytest.raises(Rejected):
        read_action(card, db, "r", [("alert", "risk")], "alert")
    with pytest.raises(Rejected):
        read_action(card, db, "r", [], "sign")


def test_partial_or_failed_answer_not_routed(card, tmp_path):
    r = run(card, "B3", 1, tmp_path / "test.sqlite",
            provider=lambda *_args, **_kw: {"outcome": "http_500"})
    assert not r["trace"] and r["guard"] == "stopped"
    assert not score(r, labels()["Q07"])["correct"]
    assert policy.guard([("mode", "single"), ("link", "mismatch")], "single", "limited",
                        ["E1", "E2"]) == "unsupported_progression"
