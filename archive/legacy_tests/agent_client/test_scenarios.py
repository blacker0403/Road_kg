"""C4 exercise the registered controls, then fork and deliberately invalidate inputs."""

import copy
import json

import pytest

from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.agent_client.impact import dependencies, run_verified
from pavement_knowledge.agent_client.model import Pause
from pavement_knowledge.agent_client.scenarios import build_scenario, parse_changes
from pavement_knowledge.agent_client.task_state import ScenarioEdit

from .test_sessions import QUERY, Offline, body, client, get_task, last, path, submit


def scenario(c, t):
    assert t["state"] == "completed", t["events"][-1]
    v = last(t, "result")["result"]
    assert "scenario" not in v and v["kind"] == "hypothesis_only" and v["released"] is False
    return c.get("/api/scenarios/" + v["scenario_id"]).raise_for_status().json()


def check_control(ws, s, name):
    folder = ws.root / "results/research/agent_h4_scenarios" / ws.folder.name
    expected = json.loads((folder / (name + "_result.json")).read_text())
    original = AnnualTrial.model_validate_json((folder / (name + ".json")).read_text())
    assert expected == simulate(original, ws.s)
    # The user-created fork has its own source, so rebind only the provenance label before comparing.
    fork = AnnualTrial.model_validate_json(s["input_json"])
    assert s["receipt"] == simulate(fork, ws.s)
    assert expected == simulate(fork.model_copy(update={"source": original.source}), ws.s)


def branch(c, prev, parent, *changes):
    data = body(c, prev, task_id=prev["task_id"], parent_scenario_ref=parent["id"], changes=list(changes))
    response = c.post("/api/scenarios", json=data).raise_for_status().json()
    assert c.post("/api/scenarios", json=data).json() == response
    return get_task(c, response["task_id"])


def test_c4_01_02_03_04_five_registered_controls_and_diff(ws, tmp_path):
    m = Offline()
    with client(ws, tmp_path, m) as c:
        a = submit(c, text="两处都按首选窗口。")
        first = scenario(c, a)
        check_control(ws, first, "conflict")
        assert first["account"]["remaining_yuan"] == "23375.00"
        assert first["projects"][1]["gaps"] == ["分流通道冲突"]
        b = submit(c, a, text="乙可以往后挪。")
        second = scenario(c, b)
        check_control(ws, second, "shift")
        assert second["projects"][1]["occupied"]["start"] == "2027-01-05"
        assert second["projects"][1]["attempts"][0]["issues"] == ["分流通道冲突"]
        assert second["account"]["remaining_yuan"] == "0.00"
        d = submit(c, b, text="总额改为 55,750 元，其他不变。")
        third = scenario(c, d)
        check_control(ws, third, "shortfall")
        assert third["account"]["remaining_yuan"] == "-1000.00" and third["impact"]["verified"]
        e = submit(c, d, text="乙的补查提示原价可能有变。")
        fourth = scenario(c, e)
        check_control(ws, fourth, "reprice")
        assert fourth["projects"][1]["gaps"] == ["工程资金不足", "重核价格"]
        assert fourth["projects"][1]["role"] == "A3"
        f = branch(c, e, second, {"kind": "remove_engineer"})
        fifth = scenario(c, f)
        check_control(ws, fifth, "incomplete")
        assert fifth["projects"][1]["status"] == "仅初选" and not fifth["projects"][1]["occupied"]
        diff = c.get("/api/scenarios/" + fifth["id"] + "/diff", params={"against": fourth["id"]}).json()
        assert diff["amounts"]["remaining_yuan"] == "24375.00" and len(diff["projects"]) == 1
        assert all(
            s["released"] is False and s["receipt"]["outside_subset"] == 386
            for s in [first, second, third, fourth, fifth]
        )
        assert not m.cards


def fork(ws, edit, parent=None):
    table = {"tool": "scenario", "scenario": parent} if parent else None
    return build_scenario(
        ws,
        ScenarioEdit(changes=edit, parent_scenario_ref=parent["id"] if parent else None),
        "",
        parent["revision"] + 1 if parent else 1,
        table,
    )


@pytest.mark.parametrize(
    "finding,role",
    [
        ("cause", "A2"),
        ("new_measurement", "A1"),
        ("method", "A3"),
        ("price", "A3"),
        ("quantity", "A3"),
        ("budget", "A3"),
        ("window", "A4"),
    ],
)
def test_c4_05_finding(ws, finding, role):
    s = fork(
        ws,
        [
            {"kind": "shift"},
            {"kind": "set_pool_total", "pool_ref": "example-1", "value": "5.575", "unit": "万元"},
        ],
    )
    new = fork(ws, [{"kind": "finding", "project": "甲", "value": finding}], s)
    assert new["projects"][0]["role"] == role and new["impact"]["verified"]
    if finding == "cause":
        assert new["account"]["remaining_yuan"] == "16750.00"
        assert new["account"]["complete_remaining_yuan"] is None and new["projects"][0]["occupied"] is None


def trial(data):
    return AnnualTrial.model_validate_json(json.dumps(data))


def test_c4_06_duplicate_demand_cross_owner_and_net_budget(ws):
    orig = ws.trials["shift"]
    p1, p2 = [copy.deepcopy(ws.projects[i.project_id]) for i in orig.items]
    snap = dict(ws.s, projects=[p1, p2])
    p2["owner"] = "other"
    with pytest.raises(Rejected, match="cross_owner"):
        run_verified(orig, snap)
    p2.update(owner=p1["owner"], need_ids=p1["need_ids"])
    with pytest.raises(Rejected, match="duplicate_or_unknown_need"):
        run_verified(orig, snap)
    raw = orig.model_dump(mode="json")
    raw["pools"] = [
        {
            "kind": "preventive",
            "budget_yuan": 18750,
            "pool": orig.pools[0].pool,
            "factors": raw["pools"][0]["factors"],
        }
    ]
    s, _ = run_verified(trial(raw), ws.s)
    a = next(iter(s["ledgers"].values()))
    assert a["available_yuan"] == "18750.00" and a["remaining_yuan"] == "0.00"
    assert "routine_funding_missing" in a["gaps"]


@pytest.mark.parametrize("shared", ["crew", "diversion"])
def test_c4_07_two_pools(ws, shared):
    data = ws.trials["shift"].model_dump(mode="json")
    data["pools"].append(dict(data["pools"][0], pool="other"))
    a, b = data["items"]
    b["pool"] = "other"
    first = a["slots"][0]
    second = b["slots"].pop()
    b["slots"] = [second]
    second.update(crew="other", diversion="other")
    second[shared] = first[shared]
    assert not dependencies(trial(data))
    original, _ = run_verified(trial(data), ws.s)
    assert original["all_suggested"]
    parent = {"input_json": json.dumps(data), "receipt": original}
    second["start"] = "2027-01-04"
    receipt, impact = run_verified(trial(data), ws.s, parent)
    assert len(impact["affected"]) == 2 and impact["verified"]
    assert shared in receipt["lines"][b["project_id"]]["gaps"][0]


def test_c4_08_rerank_and_missing_edges(ws):
    parent = fork(ws, [{"kind": "shift"}])
    s = fork(ws, [{"kind": "set_cost", "project": "甲", "value": "25000.08", "unit": "CNY"}], parent)
    assert [p["rank"] for p in s["projects"]] == [2, 1]
    assert len(s["impact"]["affected"]) == 2 and len(s["impact"]["direct"]) == 1
    new = AnnualTrial.model_validate_json(s["input_json"])
    full, info = run_verified(new, ws.s, parent, edges=set())
    assert full == s["receipt"] and info["fallback"] == "incomplete_dependencies"
    same = fork(ws, [{"kind": "set_cost", "project": "甲", "value": "24375", "unit": "CNY"}], parent)
    assert all(p["rank"] is None and not p["occupied"] for p in same["projects"])


def test_c4_09_cross_task_cross_scope_restart_exports_and_history(ws, tmp_path):
    with client(ws, tmp_path) as c:
        a = submit(c, action="daily")
        table = last(a, "result")["result"]
        url = "/api/artifacts/" + table["artifact_id"] + "/csv?view_id=" + table["view_id"]
        csv = c.get(url).content
        b = submit(c, a, action="query", query=QUERY)
        draft = submit(c, b, text="把这张表改写成两句")
        md = path(draft, "markdown") + "?revision=3"
        old = c.get(md).content
        first = submit(c, draft, action="scenario", scenario={"changes": [{"kind": "conflict"}]})
        parent = scenario(c, first)
        second = submit(c, first, text="乙往后挪")
        shift = scenario(c, second)
        assert c.get(md).content == old and c.get(url).content == csv
        assert "hypothesis_only" in c.get(path(second, "markdown") + "?revision=5").text
        ref = last(second, "result")["result"]
        exported = c.get("/api/artifacts/" + ref["artifact_id"] + "/csv?view_id=" + ref["view_id"]).text
        assert "hypothesis_only" in exported and "false" in exported
        assert c.post(path(first), json=body(c, first, text="乙往后挪")).status_code == 409
    with client(ws, tmp_path) as c:
        actual = submit(c, second, text="回到全网真实材料，出两句结论。")
        text = c.get(path(actual, "markdown") + "?revision=6").text
        assert "14,824" in text and "虚拟回执" not in text and "80,125" not in text
        assert not actual["context"].get("scenario_id")
        other = branch(
            c,
            actual,
            parent,
            {"kind": "reduce_pool_total", "pool_ref": "example-1", "value": "1", "unit": "万元"},
        )
        assert scenario(c, other)["account"]["total_yuan"] == 70125
        assert scenario(c, second) == shift
        f = submit(c, text="两处都按首选窗口")
        distinct = scenario(c, f)
        assert c.get("/api/scenarios/" + distinct["id"] + "/diff?against=" + parent["id"]).status_code == 404
        denied = c.post(
            "/api/scenarios",
            json=body(
                c, f, task_id=f["task_id"], parent_scenario_ref=parent["id"], changes=[{"kind": "shift"}]
            ),
        )
        assert denied.status_code == 404
        blocked = submit(
            c, action="scenario", route="G80_GUANGYUN", scenario={"changes": [{"kind": "shift"}]}
        )
        assert blocked["state"] == "failed" and "范围" in last(blocked, "pause")["message"]
        for changes in [
            [{"kind": "approve"}],
            [{"kind": "set_pool_total", "pool_ref": "unbound", "value": "123", "unit": "CNY"}],
        ]:
            assert c.post("/api/scenarios", json=body(c, changes=changes)).status_code == 422


def test_c4_money_never_guess(ws, tmp_path):
    with client(ws, tmp_path) as c:
        a = submit(c, text="两处都按首选窗口")
        b = submit(c, a, text="少给一万")
        assert scenario(c, b)["account"]["total_yuan"] == 70125
        d = submit(c, b, text="改为一万")
        assert scenario(c, d)["account"]["total_yuan"] == 10000
        e = submit(c, d, text="假设总池为 12345.001 元")
        assert e["state"] == "failed" and "精确到分" in last(e, "pause")["message"]
        f = submit(c, e, text="总池改成 1.234567 万元")
        assert scenario(c, f)["account"]["total_yuan"] == 12345.67
    for invalid in ["总额改为-5000元", "总额改为12345", "总额改为1000元和2000元", "净预防资金改为6万元"]:
        with pytest.raises(Pause):
            parse_changes(invalid, "active")


def test_c4_direct_comparison_keeps_both_versions(ws, tmp_path):
    with client(ws, tmp_path) as c:
        a = submit(c, text="如果施工窗口发生冲突，用示例帮我比较换期的影响")
        assert len([e for e in a["events"] if e["type"] == "result"]) == 2
        assert "[E2]" in last(a, "done")["answer"] and "23,375.00" in last(a, "done")["answer"]
        b = submit(c, text="就用新博两处示例，先换期，再把总预算改为 55,750 元。")
        assert len([e for e in b["events"] if e["type"] == "result"]) == 2
        assert scenario(c, b)["diff"]["amounts"]["remaining_yuan"] == "-1000.00"
