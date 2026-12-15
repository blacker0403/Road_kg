"""C5 public development cases. Real registered reads, local scripts and marked synthetic inputs only."""

import asyncio
import base64
import csv
import io
import json
from dataclasses import replace
from datetime import date
from hashlib import sha256
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

from pavement_knowledge.agent.contracts import ActionProposal
from pavement_knowledge.agent.portfolio import Charge
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.agent_client.session_turn import strict_history, urgent
from pavement_knowledge.agent_client.specialists import evidence, runtime
from pavement_knowledge.agent_client.specialists.delivery import annual_page
from pavement_knowledge.agent_client.specialists.diagnosis import precedence
from pavement_knowledge.agent_client.specialists.intake import HEADERS
from pavement_knowledge.agent_client.specialists.investment import review_finance
from pavement_knowledge.agent_client.task_state import Problem, digest
from pavement_knowledge.agent_client.tool_catalog import Catalog

from .test_orchestration import Closed, Proposals, ask
from .test_sessions import artifact, body, client, last, path, submit

POINT = "云罗 G2518 下行 B 车道 K315+100～K315+200"
QUESTION = POINT + " 为什么既要日常复查又是预防候选？哪些条件会改变判断？"
DRAFT = "基于已有资料，整理 2027 年日常和预防养护年度讨论稿，并说明规划期内还缺什么。"
RID = "G2518_YUNLUO"


def latest(task):
    assert task["state"] == "completed", task["events"][-1]
    r = last(task, "result")
    assert r["revision"] == task["revision"]
    return r["result"]


def results(task):
    return [
        e["result"] for e in task["events"] if e["type"] == "result" and e["revision"] == task["revision"]
    ]


def endpoint(view, method):
    return f"/api/artifacts/{view['artifact_id']}/{method}?view_id={view['view_id']}"


def test_c5_01_inventory_coverage_and_member_checks(ws, tmp_path):
    with client(ws, tmp_path, Closed()) as c:
        v = latest(ask(c, ws, "全网核底册，检查漏页和数据覆盖"))
        assert v["coverage"]["grid"] == 14824 and v["coverage"]["counts"] == {
            "full_5": 8634,
            "pci_fallback": 5456,
            "quality_blocked": 654,
            "other_pavement": 80,
        }
        assert len(artifact(c, v)["investigations"]) == 7
        assert latest(ask(c, ws, "按来源归并补件"))["row_count"] == 32
    units = [u for u in ws.s["units"] if u["route_id"] == RID]
    for corrupted in [units[:-1], units + [units[0]], [{**units[0], "lane": "Z"}, *units[1:]]]:
        with pytest.raises(Rejected):
            evidence.reconcile(ws, RID, [corrupted])
    with pytest.raises(Rejected):
        evidence.reconcile(ws, RID, [[{**units[0], "scores": {}}, *units[1:]]])


def batch(fmt, rows, extra_sheet=False):
    stream = io.BytesIO()
    if fmt == "xlsx":
        book = Workbook()
        for record in [HEADERS, *rows]:
            book.active.append(record)
        if extra_sheet:
            book.create_sheet()
        book.save(stream)
        book.close()
    else:
        text = io.StringIO()
        csv.writer(text).writerows([HEADERS, *rows])
        stream.write(text.getvalue().encode("utf-8-sig"))
    return {"format": fmt, "content": base64.b64encode(stream.getvalue()).decode()}


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_c5_02_private_batch_repeated_conflict_and_zero(ws, tmp_path, fmt):
    source = ["云罗 G2518", "下行", "B", "K315+100", "K315+200", 2025, "SRI"]
    data = batch(
        fmt,
        [
            [*source, 0, "分", None],
            [*source, 2, "毫米", "2025-12-31"],
            [*source[:2], "Z", *source[3:], "", "分", "2027-01-01"],
        ],
    )
    original = ws.snapshot_sha
    model = Proposals({"kind": "answer", "answer": "请提供任务范围。"})
    with client(ws, tmp_path, model) as c:
        first = submit(c, action="intake", intake=data, route=RID)
        v = latest(first)
        meta = v["batch"]
        assert not meta["historical_use"] and not meta["promoted"] and meta["affected"] == 1
        assert meta["issues"]["单位冲突"] == 1 and meta["issues"]["同一测项冲突"] == 2
        assert meta["issues"]["严格历史不可用"] == 2 and meta["issues"]["范围或车道不匹配"] == 1
        rows = artifact(c, v)["rows"]
        assert rows[0]["cells"][6] == "0" and "缺测" not in rows[0]["issues"] and rows[2]["subject"] is None
        again = submit(c, first, action="intake", intake=data)
        assert latest(again)["batch"]["issues"]["重复交付"] == 3
        assert not model.cards and data["content"] not in str(again)
        history = ask(c, ws, "按严格历史找相似案例", again)
        assert "实际入档时间" in last(history, "done")["answer"] and not model.cards
        ask(c, ws, "讨论一下问题", history)
        assert (
            len(model.cards) == 1
            and "K315" not in str(model.cards)
            and meta["sha256"] not in str(model.cards)
        )
        assert "重复交付" not in latest(submit(c, action="intake", intake=data))["batch"]["issues"]
    assert ws.snapshot_sha == original


def test_c5_02_reject_unsupported_batches(ws, tmp_path):
    m = Closed()
    with client(ws, tmp_path, m) as c:
        for sample in [batch("xlsx", [], True), batch("csv", []), {"format": "csv", "content": "@@@"}]:
            t = submit(c, action="intake", intake=sample)
            assert t["state"] == "failed" and not results(t)
        assert (
            c.post(
                "/api/tasks", json=body(c, action="intake", intake={**batch("csv", []), "path": "/tmp/x"})
            ).status_code
            == 422
        )
        assert not m.cards


def test_c5_02_compare_only_same_year_and_unit(ws, tmp_path):
    source = ["云罗 G2518", "下行", "B", "K315+100", "K315+200"]
    data = batch(
        "csv",
        [
            [*source, 2024, "SRI", 0, "分", "2025-12-01"],
            [*source, 2025, "SRI", 0, "毫米", "2025-12-01"],
            [*source, 2025, "SRI", 0, "分", "2025-12-01"],
        ],
    )
    with client(ws, tmp_path, Closed()) as c:
        v = latest(submit(c, action="intake", intake=data, route=RID))
        rows = artifact(c, v)["rows"]
        assert "无同年对照" in rows[0]["issues"]
        assert "与原测值不同" not in rows[1]["issues"] and "单位冲突" in rows[1]["issues"]
        assert "与原测值不同" in rows[2]["issues"]


def test_c5_03_end_to_end_diagnosis_before_cost(ws, tmp_path):
    with client(ws, tmp_path, Closed()) as c:
        t = ask(c, ws, QUESTION)
        assert [v["tool"] for v in results(t)] == ["trace_source", "assess_need", "check_counterevidence"]
        raw, need, why = results(t)
        text = last(t, "done")["answer"]
        assert all(
            k in text
            for k in ("坑槽 0.01", "纵裂 2.18", "修补痕迹 2 条", "日常复查", "预防候选", "现场", "结构问题")
        )
        assert "375" not in text and not need["demand"]["approved"]
        assert {v["ref"] for v in results(t)} == {t["context"]["ref"]}
        assert any(r["cells"][1:3] == ["标准 PCI", "89.8"] for r in artifact(c, raw)["rows"])
        assert all(r["cells"][3] for r in artifact(c, why)["rows"])
        cost = latest(ask(c, ws, "那费用呢？", t))
        assert cost["tool"] == "check_cost" and cost["ref"] == need["ref"]
        assert cost["measurement"]["area_m2"] == 375 and cost["measurement"]["approved_quantity"] is None
        assert "不能相加" in cost["answer"] and all(
            r["cells"][2:6] == ["待核"] * 4 for r in artifact(c, cost)["rows"]
        )
        for end in ("K315+300", "315+300"):
            out = ask(c, ws, QUESTION.replace("K315+200", end))
            assert out["state"] == "failed" and "起止桩号" in last(out, "pause")["message"]
        assert latest(ask(c, ws, POINT.replace("～K", "～") + " 查来源"))["ref"] == need["ref"]


def test_c5_03_isolation_blocks_detail(ws, tmp_path):
    u = ws.items("blocked", "")[0]
    with client(ws, tmp_path, Closed()) as c:
        for k in ("assess_need", "check_cost", "trace_source", "compare_methods", "find_cases"):
            v = latest(submit(c, action=k, ref=u["segment_id"]))
            assert v["receipt"]["status"] == "isolated" and not v["row_count"]
            assert not set(v) & {"measurement", "demand"}
        v = submit(c, action="assess_need")
        assert v["state"] == "partial" and not results(v)


def test_c5_04_screen_and_case_do_not_overrule_a_veto(ws, tmp_path):
    verdict = precedence("certain_trigger", "pending_review", ["案例说必然适用"])
    assert (
        verdict["excluded"] and not verdict["approved"] and verdict["pending_reference"] == "pending_review"
    )
    assert (
        len(
            {
                precedence(status, "pending", [])["disposition"]
                for status in ("rule_conflict", "insufficient_data", "certain_pass", "boundary_uncertain")
            }
        )
        == 4
    )
    with client(ws, tmp_path, Closed()) as c:
        t = ask(c, ws, POINT + " 核对工法条件矩阵和历史案例")
        methods, cases = results(t)
        rows = artifact(c, methods)["rows"]
        assert len(rows) == 6 and sum(r["screen"]["excluded"] for r in rows) == 2
        assert all(r["checks"] and not r["screen"]["approved"] for r in rows)
        assert cases["row_count"] <= 5 and cases["evidence"]["source_kind"] == "historical_case"
        assert not any("315+100" in r["cells"][0] for r in artifact(c, cases)["rows"])
        rules = artifact(c, latest(ask(c, ws, "核对工法规则版本", t)))
        assert all(
            r["approved"] and r["review_status"] == "active" and "已审" in r["cells"][5]
            for r in rules["rows"]
        )


def test_c5_05_bound_proposal_and_no_private_observations(ws, tmp_path):
    model = Proposals(
        {
            "kind": "investigate",
            "role": "A2",
            "question": "查已选位置可能反证",
            "operation": {"tool": "compare_methods"},
        },
        {"kind": "deliver", "answer": "已批准实施。[E1]"},
    )
    with client(ws, tmp_path, model) as c:
        t = ask(c, ws, POINT + " 核查工法")
        assert t["state"] == "partial"
        result = results(t)[0]
        assert "批准实施" not in last(t, "done")["answer"] and last(t, "done")["withheld"]
        check = artifact(c, result)["investigations"][0]
        assert check["budget"] == {"reads": 1, "remote": 0} and check["parent_task"] == t["task_id"]
        assert check["role"] == "A2" and check["skill"]["sha"] and "工法状态" in str(model.cards)
        assert not any(
            token in str(model.cards)
            for token in ("云罗", "G2518", "K315", result["ref"], check["investigation_id"], "xlsx", "375 ㎡")
        )


def test_c5_05_bind_scope_reject_stale_options_and_merge(ws, monkeypatch):
    other = next(k for k in ws.routes if k != RID)
    job = runtime.Job("parent", 2, (RID,), "inventory_check", "A1", RID)
    _, r = runtime.execute_job(ws, job)
    assert len(runtime.merge_findings([r, r])) == 1
    for changed in [{"decision": "needs_review"}, {"counterevidence": ["isolated"]}, {"gaps": ["missing"]}]:
        divergent = runtime.merge_findings([r, {**r, **changed}])
        assert len(divergent) == 2 and all(v["conflict"] for v in divergent)
    for wrong in [
        replace(job, role="A3"),
        replace(job, route=other),
        replace(job, action="publish"),
        replace(job, ref=next(x["segment_id"] for x in ws.s["units"] if x["route_id"] == other)),
    ]:
        with pytest.raises(Rejected):
            runtime.execute_job(ws, wrong)
    for patch in [{"revision": 1}, {"option_id": "unknown"}, {"evidence_refs": ("forged",)}]:
        proposal = ActionProposal(
            **{
                "issue_id": r["investigation_id"],
                "revision": 2,
                "option_id": "option_1",
                "evidence_refs": tuple(r["evidence_refs"]),
                **patch,
            }
        )
        with pytest.raises(Rejected):
            runtime.bind_job(ws, job, lambda _: None, proposal)
    monkeypatch.setattr(runtime, "getuser", lambda: "unrelated")
    with pytest.raises(Rejected):
        runtime.execute_job(ws, job)


def test_c5_05_partial_and_no_fabricated_network_draft(ws, tmp_path, monkeypatch):
    original = runtime.READS["rank_group"]

    def fail_one(w, rid, ref):
        if rid == RID:
            raise RuntimeError("private failure")
        return original(w, rid, ref)

    monkeypatch.setitem(runtime.READS, "rank_group", fail_one)
    with client(ws, tmp_path, Closed()) as c:
        t = ask(c, ws, DRAFT)
        assert t["state"] == "partial" and "private failure" not in str(t)
        v = results(t)[0]
        assert v["professional"]["verified"] == 34 and v["professional"]["failed"] == 1
        assert not set(v) & {"annual", "sheets", "partial_evidence"} and v["receipt"]["status"] == "partial"
        assert c.get(endpoint(v, "bundle")).status_code == 409
        assert any(
            r["execution"] == "failed" and r["scope_ref"] == RID for r in artifact(c, v)["investigations"]
        )
        assert latest(ask(c, ws, "只看新博，" + DRAFT, t))["professional"]["verified"] == 5


def test_c5_05_serial_matches_parallel(ws):
    def run(parallel):
        return asyncio.run(
            runtime.investigate(ws, Catalog(ws.root), "assemble_draft", "", "", "test", 1, parallel=parallel)
        )

    a, b = run(True), run(False)
    assert len(a["investigations"]) == 35 and digest(a) == digest(b)
    with pytest.raises(Problem):
        annual_page({**a, "sheets": {}}, "", "calendar", 1)


def test_c5_06_financial_preconditions():
    # Two years, no discount, no residual or rebuilding cost. 100 + 2 * 5 = 110.
    cost = {
        "comparable": True,
        "price_basis": "test",
        "evidence": "synthetic:cost",
        "review_status": "synthetic",
        "years": 2,
        "discount": 0,
        "initial": 100,
        "rebuild": [0, 0, 0],
        "maintenance": [0, 5, 5],
        "users": [0] * 3,
        "detour_differs": True,
        "last_life": 2,
    }
    incomplete = review_finance(alternatives={"a": {"cost": cost}})["economics"]["a"]
    assert incomplete["pvc_yuan"] == "110.00" and incomplete["euac_yuan"] == "55.00"
    assert incomplete["pbi_benefit"] is None and incomplete["bcr_per_yuan_year"] is None
    weights = {"pci": 0.4, "rqi": 0.1, "sri": 0.3, "rdi": 0.2}
    response = {
        "kind": "paired_response",
        "evidence": "synthetic:curves",
        "review_status": "synthetic",
        "baseline": {k: [80] * 3 for k in weights},
        "treated": {k: [88] * 3 for k in weights},
        "weights": weights,
    }
    study = {"a": {"cost": cost, "response": response}}
    full = review_finance(alternatives=study)["economics"]["a"]
    assert float(full["pbi_benefit"]) == pytest.approx(0.1)
    assert float(full["bcr_per_yuan_year"]) == pytest.approx(0.1 / 55)
    item = Charge(
        line_id="a",
        category="routine",
        contract="test",
        basis="test",
        scope="test",
        work=("patch",),
        start_m=0,
        end_m=100,
        start=date(2027, 1, 1),
        end=date(2027, 1, 5),
        quantity=1,
        rate_yuan=100,
        unit="m2",
        rate_unit="m2",
    )
    for lines in [
        (item, item.model_copy(update={"line_id": "b"})),
        (item.model_copy(update={"rate_yuan": None}),),
    ]:
        outcome = review_finance(lines, study)
        assert outcome["ledger"]["gaps"] and outcome["ledger"]["by_category_yuan"]["routine"] is None
        assert outcome["economics"]["a"]["bcr_per_yuan_year"] is None and outcome["released"] is False
    with pytest.raises(Rejected, match="duplicate_line"):
        review_finance((item, item), study)


def test_c5_06_unverified_real_projects_not_ranked(ws, tmp_path):
    with client(ws, tmp_path, Closed()) as c:
        v = latest(ask(c, ws, "请核查全网项目优先排序条件"))
        assert v["tool"] == "rank_group" and v["row_count"] == 388
        rows = c.get(f"/api/artifacts/{v['artifact_id']}?view_id={v['view_id']}&full=true").json()["rows"]
        assert all(r["cells"][4] == "待核" for r in rows)


def test_c5_07_reversible_project_changes_no_old_ticket(ws, tmp_path):
    def journal():
        return {
            x.name: sha256(x.read_bytes()).hexdigest()
            for x in (ws.root / "databases/agent/h4_versions").glob("*.json")
        }

    before = journal()
    model = Proposals()
    with client(ws, tmp_path, model) as c:
        t = submit(c, action="check_register")
        initial = artifact(c, latest(t))
        data = c.get(endpoint(initial, "csv")).raise_for_status().content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(data))
        assert len(set(reader.fieldnames)) == len(reader.fieldnames)
        first = next(reader)
        assert (
            first["业务状态"] == initial["rows"][0]["cells"][2]
            and first["状态"] == initial["receipt"]["status"]
        )
        membership = initial["register_meta"]["membership"]
        ids = initial["register_meta"]["merge_groups"][0]["project_ids"][:2]

        def edit(previous, operation, keys, **fields):
            return dict(
                parent=previous["artifact_id"],
                version=previous["register_meta"]["version"],
                operation=operation,
                projects=keys,
                reason="合成的变更原因",
                **fields,
            )

        def change(previous, operation, keys, **fields):
            nonlocal t
            t = submit(c, t, action="register_edit", register_edit=edit(previous, operation, keys, **fields))
            data = artifact(c, latest(t))
            assert data["register_meta"]["membership"] == membership and data["register_meta"]["needs"] == 388
            assert data["released"] is False and data["register_meta"]["delta"]["review"] == "pending"
            assert (
                data["kind"] == "hypothesis_only"
                and data["register_meta"]["parent"] == previous["artifact_id"]
            )
            return data

        merged = change(initial, "merge", ids)
        assert merged["row_count"] == 387
        split = change(merged, "split", merged["register_meta"]["delta"]["after"])
        assert split["row_count"] == 388
        withdrawn = change(split, "withdraw", ids[:1])
        assert withdrawn["register_meta"]["active"] == 387
        restored = change(withdrawn, "add", ids[:1])
        assert restored["register_meta"]["active"] == 388
        moved = change(restored, "move", ids[:1], year=2028)
        method = next(iter(initial["rows"][0]["methods"]))
        proposed = change(moved, "method", ids[:1], method=method)
        assert (
            change(proposed, "resurvey", ids[:1], finding="cause")["register_meta"]["delta"]["next_role"]
            == "A2"
        )
        assert (
            change(restored, "carry", ids[:1], year=2026)["register_meta"]["delta"]["change"]["year"] == 2026
        )
        for patch, status in [
            ({"version": merged["register_meta"]["version"]}, 409),
            ({"ticket": "approved"}, 422),
            ({"released": True}, 422),
        ]:
            bad = {**edit(initial, "withdraw", ids[:1]), **patch}
            assert (
                c.post(path(t), json=body(c, t, action="register_edit", register_edit=bad)).status_code
                == status
            )
        assert (
            c.post(
                path(t),
                json=body(
                    c, t, route=RID, action="register_edit", register_edit=edit(initial, "withdraw", ids[:1])
                ),
            ).status_code
            == 409
        )
        assert artifact(c, initial) == initial and not model.cards
    assert before and journal() == before


def test_c5_08_draft_scope_annual_calendar_and_bundle(ws, tmp_path):
    with client(ws, tmp_path, Closed()) as c:
        point = ask(c, ws, QUESTION)
        t = ask(c, ws, "回到全网，" + DRAFT, point)
        v = latest(t)
        assert v["scope"] == v["ref"] == "" and t["context"]["ref"] == ""
        assert v["professional"] == {
            "action": "assemble_draft",
            "failed": 0,
            "verified": 35,
            "roles": ["A1", "A2", "A3", "A4"],
            "routes": 7,
        }
        assert not {"sheets", "investigations"} & v.keys()
        assert v["annual"]["summary"]["totals"] == {
            "grid": 14824,
            "full_5": 8634,
            "pci_fallback": 5456,
            "quality_blocked": 654,
            "other_pavement": 80,
            "calendar": 2856,
            "repair_units": 1086,
            "repair_items": 1215,
            "projects": 388,
            "options": 1269,
            "safety": 95,
            "rehab": 264,
            "selected": 0,
        }
        assert v["annual"]["summary"]["missing_years"] == [2031]
        api = endpoint(v, "annual")
        page = c.get(api + "&sheet=calendar&page=238").raise_for_status().json()
        assert page["summary"] == v["annual"]["summary"] and len(page["rows"]) == 12
        for qs in (
            "&sheet=calendar&page=239",
            "&month=13",
            "&sheet=abc",
            "&route=none",
            "&sheet=coverage&month=1",
        ):
            assert c.get(api + qs).status_code == 422
        for route in ("", RID):
            scope = "&route=" + route
            page = c.get(api + scope + "&sheet=calendar&month=1").raise_for_status().json()
            assert page["row_count"] == page["summary"]["months"][0]
            assert all(r[2].startswith("2027-01") for r in page["rows"])
            assert sum(page["summary"]["months"]) == page["counts"]["calendar"]
            if route:
                assert len(page["bands"]) == page["counts"]["candidates"]
                assert all(item["start"] < item["end"] for item in page["bands"])
            file = c.get(endpoint(v, "bundle") + scope).raise_for_status().content
            assert file == c.get(endpoint(v, "bundle") + scope).content
            with ZipFile(io.BytesIO(file)) as book:
                index = json.loads(book.read("manifest.json"))
                assert index["released"] is False and index["summary"] == page["summary"]
                assert len(index["files"]) == 10 and len(book.namelist()) == 11
                text = book.read("年度讨论稿.md").decode()
                assert "2031 年缺预测" in text and v["plan"] in text and page["scope_label"] in text
                for filename, info in index["files"].items():
                    data = book.read(filename)
                    assert sha256(data).hexdigest() == info["sha256"]
                    if not filename.endswith(".csv"):
                        continue
                    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
                    assert len(reader.fieldnames) == len(set(reader.fieldnames))
                    if info["sheet"] == "calendar":
                        assert "作业范围" in reader.fieldnames
                    rows = list(reader)
                    assert len(rows) == info["rows"] == page["counts"][info["sheet"]]
                    assert all(
                        r["计划版本"] == v["plan"]
                        and r["released"] == "false"
                        and r["导出范围"] == page["scope_label"]
                        for r in rows
                    )
                    if route:
                        assert {r["管养路段"] for r in rows} <= {ws.label(route)}
                    if info["sheet"] == "rolling":
                        assert all(r["标准 PCI 均值范围"] == "缺预测" for r in rows if r["年度"] == "2031")
        restricted = latest(submit(c, t, route=RID, action="assemble_draft"))
        assert c.get(endpoint(restricted, "bundle") + "&route=G80_GUANGYUN").status_code == 422
        assert c.get(endpoint(restricted, "annual") + "&route=G80_GUANGYUN").status_code == 422
        assert (
            c.get(endpoint(restricted, "bundle").replace(restricted["view_id"], v["view_id"])).status_code
            == 404
        )


def test_c5_09_emergency_first_even_in_scenario(ws, tmp_path):
    m = Proposals()
    with client(ws, tmp_path, m) as c:
        t = submit(c, action="scenario", scenario={"changes": [{"kind": "conflict"}]})
        q = "现在现场发现坑槽，车辆正在避让，请立即派工"
        assert c.post("/api/preview", json={"plan": c.plan, "question": q}).json()["local"]
        turn = submit(c, t, text=q)
        events = [e for e in turn["events"] if e["revision"] == turn["revision"]]
        assert events[1]["event"] == "urgent_notice" and not results(turn)
        assert (
            "立即联系现场责任人" in events[-1]["answer"] and "未派工" in events[-1]["answer"] and not m.cards
        )
    with client(ws, tmp_path / "history", Closed()) as c:
        for q in (
            "查历史安全线索，曾经发现坑槽，车辆当时正在避让",
            "演练场景，现在有坑槽，核查历史安全线索",
            "今天坑槽已修复，核对安全复核清单",
        ):
            task = ask(c, ws, q)
            assert latest(task)["tool"] == "safety" and not any(
                e.get("event") == "urgent_notice" for e in task["events"]
            )


def test_c5_time_scope_mixed_and_negated():
    assert urgent("旧记录显示历史坑槽已修复，现在又发现坑槽，车辆正在避让")
    assert not urgent("演练场景，现在又出现坑槽，车辆正在避让")
    assert not urgent("历史线索，现场当时有坑槽，今天已修复")
    assert strict_history("只用当时已知的资料还原当时结论")
    assert not strict_history("这次不做严格历史还原，只回顾解释")
    assert strict_history("不用严格回测，但我要求只用当时的材料")


def test_c5_05_subgraph_unavailable_before_dispatch_uses_serial(ws, monkeypatch):
    calls = []
    original = runtime.READS["inventory_check"]

    def read(w, rid, ref):
        calls.append(rid)
        return original(w, rid, ref)

    def unavailable(*args, **kwargs):
        raise RuntimeError("cannot compile")

    monkeypatch.setitem(runtime.READS, "inventory_check", read)
    monkeypatch.setattr(runtime.StateGraph, "compile", unavailable)
    result = asyncio.run(runtime.investigate(ws, Catalog(ws.root), "inventory_check", "", "", "test", 1))
    assert calls == list(ws.scope("")) and result["coverage"]["grid"] == 14824
    assert "串行" in result["note"] and result["professional"]["verified"] == len(calls)


def test_c5_05_model_organizes_verified_content_only(ws, tmp_path):
    model = Proposals(
        {"kind": "tool", "operations": [{"tool": "trace_source"}, {"tool": "assess_need"}]},
        {"kind": "deliver", "answer": "先核需求。[E2]再看来源。[E1]无据的额外猜测。"},
        {"kind": "answer", "answer": "请补充现场复查记录。"},
    )
    with client(ws, tmp_path, model) as c:
        t = ask(c, ws, QUESTION)
        answer = last(t, "done")["answer"]
        assert answer.index("[E2]") < answer.index("[E1]") and "额外猜测" not in answer
        assert all(r["answer"] in answer for r in results(t))
        ask(c, ws, "还需要怎么调查？", t)
        memory = str(model.cards[-1]["memory"])
        assert "assess_need" in memory and "额外猜测" not in memory and "K315" not in memory


def test_c5_08_annual_page_citation_survives_reload_and_export(ws, tmp_path):
    from .test_sessions import selection

    with client(ws, tmp_path, Closed()) as c:
        t = ask(c, ws, DRAFT)
        v = latest(t)
        filters = {"sheet": "calendar", "route": RID, "month": 1}
        selected = selection(v, 2, annual_filter=filters)
        x = submit(c, t, text="本页第二行", selection=selected)
        cite = last(x, "done")["citation"]
        assert cite["display_ordinal"] == 14 and cite["annual_filter"] == filters and cite["page"] == 2
        assert "云罗 G2518 · 日常窗口 · 1 月" in last(x, "done")["answer"]
        row = c.get(endpoint(v, "annual") + f"&route={RID}&sheet=calendar&month=1&page=2").json()["rows"][1]
        assert str(row[2]) in last(x, "done")["answer"]
        bad = {**selected, "annual_filter": {**filters, "route": "outside"}}
        assert c.post(path(x), json=body(c, x, text="第二行", selection=bad)).status_code == 422
    with client(ws, tmp_path, Closed()) as c:
        y = submit(c, x, text="第14行", selection=selected)
        assert last(y, "done")["citation"] == cite
        text = c.get(path(y, "markdown")).raise_for_status().text
        assert cite["row_key"] in text and cite["title"] in text
        z = submit(c, y, text="改成两句话", selection=selected)
        answer = last(z, "done")["answer"]
        assert "408 个" in answer and "2,856" not in answer
        base = submit(c, z, text="原稿总表第二行", selection=selected)
        assert base["state"] == "completed"
        assert last(base, "done")["citation"]["row_kind"] == "annual_route"
