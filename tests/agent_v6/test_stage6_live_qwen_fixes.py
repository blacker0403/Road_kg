"""Offline regressions for the four Qwen4 JSON-protocol frictions."""
from pathlib import Path
from tempfile import TemporaryDirectory
from html import unescape
import json

import pytest

from pavement_knowledge.agent_v6 import evolution_loop as evo
from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.experience_bank import ExperienceBank
from pavement_knowledge.agent_v6.schemas import canonical
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from test_evolution_loop_and_sleep import cluster
from test_experience_bank import entry


def _reply(value):
    return {"content": canonical(value)}


def test_qwen_proposer_requires_single_line_plain_directive(tmp_path):
    bank = ExperienceBank(tmp_path / "state")
    target = "configs/agent_v6/skills/portfolio_plan_and_budget_tradeoff/SKILL.md"
    client = OfflineMockTransport(lambda messages, tools: _reply({
        "target": target,
        "diff": "--- a/SKILL.md\n+++ b/SKILL.md\n@@\n+补充操作",
    }))
    with pytest.raises(ValueError):
        evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"),
                              proposer="qwen", target=target, transport=client)
    assert not evo.list_proposals(bank)
    schema = evo.ProposedDiff.model_json_schema()
    assert "target" in schema["properties"]["target"]["description"]
    assert "single-line" not in schema["properties"]["diff"]["description"]
    assert "单行" in schema["properties"]["diff"]["description"]


def test_replay_missing_reference_is_an_empty_read_and_unknown_skill_still_fails(tmp_path):
    bank = ExperienceBank(tmp_path / "state")
    proposal = evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"))
    base = bank.policy()
    with TemporaryDirectory(dir=tmp_path) as directory:
        snapshot = evo._materialize(base, Path(directory) / "baseline")
        client = OfflineMockTransport([
            _reply({"operation": "read_skill", "actions": [], "completed": False,
                    "skill_id": "portfolio_plan_and_budget_tradeoff", "reference": "experience_entries.md"}),
            _reply({"operation": "read_only", "actions": [], "completed": False,
                    "skill_id": None, "reference": None}),
        ])
        row = evo._Replay(snapshot, client, base, base, 42).run(
            evo._probe_cases(proposal, base, 42)[0], proposal, 42)
        assert row["reference_bytes"] == 0
        assert row["activated_experience_ids"] == []
        assert len(client.requests) == 2

        unknown = OfflineMockTransport([_reply({
            "operation": "read_skill", "actions": [], "completed": False,
            "skill_id": "missing_skill", "reference": None,
        })])
        with pytest.raises(ValueError):
            evo._Replay(snapshot, unknown, base, base, 42).run(
                evo._probe_cases(proposal, base, 42)[0], proposal, 42)


def test_replay_contract_has_explicit_two_step_nullability_and_fixed_glossary(tmp_path):
    bank = ExperienceBank(tmp_path / "state")
    bank.propose_entry(entry())
    bank.activate_entry("exp_gap", actor="host")
    base = bank.policy()
    proposal = evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"))
    with TemporaryDirectory(dir=tmp_path) as directory:
        snapshot = evo._materialize(base, Path(directory) / "candidate")
        replay = evo._Replay(snapshot, OfflineMockTransport(), base, base, 42)
        system = replay.system
        for phrase in ("completed 必须恒为 false", "actions 必须为 []", "skill_id 和 reference 必须均为 null",
                       "禁止自造代码或附加中文说明", "cite_review_id:", "l1_screen:"):
            assert phrase in system


def test_exp_9_9_requires_bare_action_codes_and_normalizes_exact_copied_tags(tmp_path):
    seen = []

    def qwen_reply(messages, tools):
        seen.append(messages[0]["content"])
        payload = json.loads(unescape(
            messages[-1]["content"].removeprefix("<user_request>").removesuffix("</user_request>")))
        items = payload["items"]
        actions = []
        if items:
            for code, text in evo._EXPERIMENT_ACTIONS.items():
                if items[0]["hint"] == text:
                    actions = [f"{code}：{text}"]
                    break
        return _reply({"entry_ids": [items[0]["entry_id"]] if items else [], "actions": actions})

    result = evo.run_exp_9_9(tmp_path, mode="qwen",
                             transport=OfflineMockTransport(qwen_reply, private=True))
    assert seen and all("裸英文代码" in prompt and "不能附加中文解释、冒号" in prompt for prompt in seen)
    assert result["external_calls"] == 36
    assert result["arms"]["versioned_supersede"]["update_behavioral_pass_rate"] == 1
