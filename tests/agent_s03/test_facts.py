from contextlib import closing

import pytest

from .support import API, HEADER, OTHER, ROW, Work, ok


def root(r):
    return API + f"/projects/{r['project_id']}/versions/{r['version']}"


def test_measured_pci_only_no_double_count_all_sources_and_read_history(tmp_path):
    with closing(Work(tmp_path)) as w:
        d = w.upload(
            w.create(),
            ROW,
            ROW,
            OTHER,
            ROW.replace(",1,", ",,").replace(",88", ",70"),
            OTHER.replace("12100,12200", "12200,12300")[:-1],
        )
        d = w.upload(d, ROW.replace(",88", ",22"), header=HEADER.replace("标准PCI", "RQI"))
        r = ok(w.confirm(ok(w.post(d))))
        path = root(r)
        q = ok(w.c.post(path + "/query", json={"question": "这段 PCI 是多少，原表在哪？"}))
        assert q["count"] == 2 and q["mean"] == 44
        assert q["actions"] == ["B1", "B4"] and q["steps"]
        measured = next(a for a in q["rows"] if a["pci"] == 88)
        assert len(measured["sources"]) == 2
        source = measured["sources"][1]
        cell = ok(w.c.get(path + "/sources/" + source["id"]))
        assert cell["verified"] and cell["source"]["cell"] == "H3"
        assert cell["source"]["raw_value"] == "88" and cell["row"]["标准PCI"] == "88"
        assert w.c.post(path + "/query", json={"question": "预测明年 PCI"}).status_code == 422
        assert w.c.post(path + "/query", json={"verified": True}).status_code == 422
    with closing(Work(tmp_path)) as w:
        history = ok(w.c.get(path + "/history"))
        assert history["runs"][0]["run_id"] == q["run_id"]
        assert "rows" not in history["runs"][0]
        replay = ok(w.c.get(path + "/history/" + q["run_id"], params={"size": 1, "page": 2}))
        assert replay["mean"] == 44 and len(replay["rows"]) == 1
        steps = ok(w.c.post(path + "/query", json={"question": "刚才做过哪些操作？"}))
        assert steps["actions"] == ["F1"] and steps["steps"] == q["steps"]


def test_same_name_different_projects_versions_and_tamper(work, tmp_path):
    w = work
    first = ok(w.confirm(w.ready(ROW)))
    p = root(first)
    q = ok(w.c.post(p + "/query", json={}))
    source = "/sources/" + q["rows"][0]["sources"][0]["id"]
    other = root(ok(w.confirm(w.ready(OTHER))))
    newer = root(ok(w.confirm(w.ready(OTHER, project_id=first["project_id"]))))
    assert not ok(w.c.get(newer + "/history"))["runs"]
    assert w.c.get(other + source).status_code == 404
    assert w.c.get(other + "/history/" + q["run_id"]).status_code == 404
    assert w.c.get(newer + "/history/" + q["run_id"]).status_code == 404
    assert ok(w.c.post(newer + "/query", json={}))["mean"] == 44
    assert ok(w.c.post(p + "/query", json={}))["mean"] == 88
    path = next(f for f in tmp_path.rglob("*.csv") if "88" in f.read_text())
    path.chmod(0o600)
    path.write_text("篡改")
    assert w.c.post(p + "/query", json={}).status_code == 409
    assert w.c.get(p + source).status_code == 409
    assert w.c.get(p + "/history/" + q["run_id"]).status_code == 409
    assert ok(w.c.post(other + "/query", json={}))["mean"] == 0


def test_latest_year_scope_and_readback_must_match(work):
    w = work
    p = root(ok(w.confirm(w.ready(ROW, OTHER.replace("2025", "2024")))))
    q = ok(w.c.post(p + "/query", json={"year": 2024}))
    assert q["count"] == 1 and q["mean"] == 0
    assert ok(w.c.post(p + "/query", json={"question": "原表在哪？"}))["run_id"] == q["run_id"]
    assert w.c.post(p + "/query", json={"year": 2025, "question": "原表在哪？"}).status_code == 409
    assert ok(w.c.post(p + "/query", json={}))["mean"] == 88
    assert w.c.post(p + "/query", json={"route": "G2"}).status_code == 422


def test_six_units_three_measurements_exposes_denominator_and_missing_only_period(work):
    scores = ["0", "86.2", "92.8", "", "未检测", "未提供"]
    rows = [
        ROW.replace("12000,12100", f"{i * 100},{i * 100 + 100}").replace(",88", "," + score)
        for i, score in enumerate(scores)
    ]
    p = root(ok(work.confirm(work.ready(*rows, rows[3].replace("2025", "2024")))))
    q = ok(work.c.post(p + "/query", json={}))
    assert (q["count"], q["total"], q["mean"]) == (3, 6, 59.666667)
    assert q["state_counts"] == {"observed": 3, "blank": 1, "not_tested": 1, "not_provided": 1}
    assert len(q["rows"]) == 6 and all(f["sources"] for f in q["rows"])
    missing = ok(work.c.post(p + "/query", json={"year": 2024}))
    assert missing["total"] == 1 and missing["count"] == 0 and missing["mean"] is None
    assert missing["rows"][0]["state"] == "blank"


def test_summary_deduplication_respects_survey_dates_batches_and_score_basis(work):
    header = HEADER + ",检测日期,检测批次,评分版本"
    detail = ROW + ",2025-02-02,A,V1"
    summary = ROW.replace(",1,", ",,").replace(",88", ",70")
    rows = [
        summary + "," + suffix
        for suffix in ("2025-02-02,A,V1", "2025-02-03,A,V1", "2025-02-02,B,V1", "2025-02-02,A,V2")
    ]
    draft = work.upload(work.create(), detail, *rows, header=header)
    p = root(ok(work.confirm(ok(work.post(draft)))))
    result = ok(work.c.post(p + "/query", json={}))
    assert result["count"] == 4 and result["summary_excluded"] == 1
    assert result["mean"] is None
    assert {g["score_version"]: g["mean"] for g in result["means"]} == {"V1": 76, "V2": 70}


def test_question_cannot_ignore_unselected_direction_or_override_a_bound_fact(work):
    down = ROW.replace("上行", "下行").replace(",88", ",61")
    path = root(ok(work.confirm(work.ready(ROW, down))))
    result = ok(work.c.post(path + "/query", json={"question": "查下行 K12+000 至 K12+100 的 PCI"}))
    assert result["count"] == 1 and result["mean"] == 61
    down_id = result["rows"][0]["id"]
    assert (
        work.c.post(path + "/query", json={"question": "查上行的 PCI", "fact_id": down_id}).status_code == 422
    )
    assert work.c.post(path + "/query", json={"question": "查下行的 PCI"}).status_code == 422


def test_replay_rejects_different_text_year_and_station_but_allows_original_scope(work):
    earlier = ROW.replace("2025", "2024").replace(",88", ",81")
    p = root(ok(work.confirm(work.ready(ROW, earlier, OTHER)))) + "/query"
    prior = ok(work.c.post(p, json={"year": 2024}))
    assert prior["mean"] == 81
    for question in ("2025 年原表在哪？", "2025 年的工作步骤呢？"):
        response = work.c.post(p, json={"question": question})
        assert response.status_code == 409 and "先查询" in response.json()["detail"]
    assert ok(work.c.post(p, json={"question": "2024 年原表在哪？"}))["run_id"] == prior["run_id"]
    selected = ok(work.c.post(p, json={"fact_id": prior["rows"][0]["id"]}))
    same = ok(work.c.post(p, json={"question": "2024 年上行 K12+000 至 K12+100 的原表在哪？"}))
    assert same["run_id"] == selected["run_id"]
    assert work.c.post(p, json={"question": "上行 K12+100 至 K12+200 的原表在哪？"}).status_code in {409, 422}
    assert work.c.post(p, json={"question": "下行的原表在哪？"}).status_code in {409, 422}


def test_year_route_section_and_direction_narrow_candidates_without_collapsing_ambiguity(work):
    older = ROW.replace("2025", "2024").replace(",88", ",78")
    down = ROW.replace("上行", "下行").replace(",88", ",61")
    second_route = ROW.replace("G1", "G2").replace(",88", ",62")
    d = work.upload(
        work.create(),
        older + ",甲",
        ROW + ",甲",
        down + ",甲",
        second_route + ",甲",
        ROW.replace(",88", ",46") + ",乙",
        header=HEADER + ",管理段",
    )
    p = root(ok(work.confirm(ok(work.post(d))))) + "/query"
    query = "上行 K12+000 至 K12+100 的 PCI 是多少？"
    assert ok(work.c.post(p, json={"question": "2024年" + query}))["mean"] == 78
    assert (
        ok(work.c.post(p, json={"question": "2025年" + query, "route": "G1", "section": "甲"}))["mean"] == 88
    )
    assert ok(work.c.post(p, json={"question": query, "year": 2025, "section": "乙"}))["mean"] == 46
    assert work.c.post(p, json={"question": query, "year": 2025, "route": "G1"}).status_code == 422
    assert (
        ok(work.c.post(p, json={"question": "查下行的 PCI", "direction": "下行", "year": 2025}))["mean"] == 61
    )
    assert work.c.post(p, json={"question": "查上行的 PCI", "direction": "下行"}).status_code == 422


def test_replay_has_its_own_execution_accounting_and_preserves_original(work):
    class SimulatedPlanner:
        def choose(self, text, context, allowed, required, trace):
            trace["model_calls"] += 1
            return required

    work.agent.model = SimulatedPlanner()
    p = root(ok(work.confirm(work.ready(ROW))))
    q = ok(work.c.post(p + "/query", json={"question": "查 PCI"}))
    assert q["origin"] == "qwen" and q["model_calls"] == 1
    work.agent.model = None
    for replay in (
        ok(work.c.post(p + "/query", json={"question": "原表在哪"})),
        ok(work.c.get(p + "/history/" + q["run_id"])),
    ):
        assert replay["origin"] == "local" and replay["model_calls"] == 0
        assert replay["original_execution"] == {"origin": "qwen", "model_calls": 1, "actions": ["B1"]}
    assert ok(work.c.get(p + "/history"))["runs"][0]["model_calls"] == 1


def test_relative_year_uses_local_calendar_and_missing_year_never_falls_back(work):
    from datetime import date

    current = date.today().year
    prior = ROW.replace("2025", str(current - 1))
    older = OTHER.replace("2025", str(current - 2))
    p = root(ok(work.confirm(work.ready(prior, older)))) + "/query"
    last = ok(work.c.post(p, json={"question": "去年的 PCI 是多少？"}))
    assert (last["mean"], last["scope"]["year"]) == (88, current - 1)
    assert work.c.post(p, json={"question": "今年的 PCI 是多少？"}).status_code == 422
    assert work.c.post(p, json={"question": "今年原表在哪？"}).status_code in {409, 422}
    assert ok(work.c.post(p, json={"question": "前年的 PCI 是多少？"}))["mean"] == 0


def test_one_character_direction_does_not_turn_history_into_a_new_read(work):
    up = ROW.replace("上行", "上").replace(",88", ",80")
    down = ROW.replace("上行", "下").replace(",88", ",60")
    path = root(ok(work.confirm(work.ready(up, down))))
    for raw, score in (("上", 80), ("下", 60)):
        q = ok(work.c.post(path + "/query", json={"direction": raw}))
        assert q["mean"] == score
        for question in ("上次的 PCI 是多少？", "上一轮的 PCI 是多少？", f"上次{raw}行的 PCI 是多少？"):
            saved = ok(work.c.post(path + "/query", json={"question": question}))
            assert saved["mean"] == score and saved["run_id"] == q["run_id"]
            assert saved["scope"] == q["scope"] and saved["actions"] == ["F1"]
        direct = ok(work.c.post(path + "/query", json={"question": f"查{raw}行的 PCI", "direction": raw}))
        assert direct["mean"] == score and direct["actions"] == ["B1"]
    assert ok(work.c.get(path + "/history"))["total"] == 4
    wrong = work.c.post(path + "/query", json={"question": "上次上行的 PCI 是多少？"})
    assert wrong.status_code in {409, 422}
    assert ok(work.c.get(path + "/history"))["total"] == 4


def test_history_never_rewrites_intent_from_an_imported_direction_label(work):
    rows = [ROW.replace("上行", "上次"), OTHER.replace("上行", "下行")]
    path = root(ok(work.confirm(work.ready(*rows))))
    q = ok(work.c.post(path + "/query", json={"direction": "上次"}))
    replay = ok(work.c.post(path + "/query", json={"question": "上次的 PCI 是多少？"}))
    assert replay["run_id"] == q["run_id"] and replay["actions"] == ["F1"]
    assert replay["mean"] == 88 and ok(work.c.get(path + "/history"))["total"] == 1


def test_up_and_down_direction_selectors_remain_distinct_for_history(work):
    path = root(ok(work.confirm(work.ready(ROW, ROW.replace("上行", "下行").replace(",88", ",60")))))
    for label, score in (("上行", 88), ("下行", 60)):
        bound = {"direction": label, "question": f"查{label}的 PCI"}
        q = ok(work.c.post(path + "/query", json=bound))
        assert q["mean"] == score and q["actions"] == ["B1"]
        replay = ok(work.c.post(path + "/query", json={"question": f"上次{label}的 PCI 是多少？"}))
        assert replay["run_id"] == q["run_id"] and replay["mean"] == score
        assert replay["actions"] == ["F1"]
    assert ok(work.c.get(path + "/history"))["total"] == 2


def test_ring_labels_reject_another_direction_on_read_history_and_source(work):
    inner = ROW.replace("上行", "内环")
    outer = ROW.replace("上行", "外环").replace(",88", ",52")
    path = root(ok(work.confirm(work.ready(inner, outer))))
    for label, opposite, value in (("内环", "外环", 88), ("外环", "内环", 52)):
        q = ok(work.c.post(path + "/query", json={"direction": label, "question": f"查{label}的 PCI"}))
        assert q["mean"] == value
        for question in (
            f"上次{opposite}的 PCI 是多少？",
            f"{opposite}的原表在哪？",
            f"上次{opposite}的原表在哪？",
        ):
            assert work.c.post(path + "/query", json={"question": question}).status_code in {409, 422}
        wrong = {"direction": label, "question": f"查{opposite}的 PCI"}
        assert work.c.post(path + "/query", json=wrong).status_code == 422
        source = ok(work.c.post(path + "/query", json={"question": f"上次{label}的原表在哪？"}))
        assert source["run_id"] == q["run_id"] and source["actions"] == ["B4"]
        assert source["scope"]["direction"] == label and source["mean"] == value
        explicit = ok(work.c.post(path + "/query", json={"question": f"上次{label}方向的原表在哪？"}))
        assert explicit["run_id"] == q["run_id"]
    assert ok(work.c.get(path + "/history"))["total"] == 2


def test_longest_direction_at_each_mention_wins_without_hiding_another_mention(work):
    rows = [
        ROW.replace("上行", label).replace(",88", f",{score}")
        for label, score in (("内环", 41), ("北内环", 57), ("北内环快线", 75), ("上次", 90))
    ]
    path = root(ok(work.confirm(work.ready(*rows))))
    question = "查北内环快线 K12+000 至 K12+100 的 PCI"
    result = ok(work.c.post(path + "/query", json={"question": question}))
    assert result["count"] == 1 and result["mean"] == 75
    held = ok(
        work.c.post(path + "/query", json={"direction": "北内环快线", "question": "查北内环快线的 PCI"})
    )
    saved = ok(work.c.post(path + "/query", json={"question": "上次北内环快线的 PCI 是多少？"}))
    assert saved["run_id"] == held["run_id"] and saved["mean"] == 75
    for question in ("上次内环的 PCI 是多少？", "上次北内环原表在哪？", "上次北内环快线和内环的原表在哪？"):
        assert work.c.post(path + "/query", json={"question": question}).status_code in {409, 422}
    assert ok(work.c.get(path + "/history"))["total"] == 2


@pytest.mark.parametrize(
    "labels,selector",
    [
        (("01", "02"), ""),
        (("K12", "K13"), ""),
        (("20", "21"), "2025年"),
        (("25", "33"), "第25车道"),
    ],
)
def test_station_year_and_lane_do_not_choose_a_direction_code(work, labels, selector):
    row = ROW.replace("12000,12100", "12010,12110").replace(",1,", ",25,")
    pair = [row.replace("上行", labels[0]), row.replace("上行", labels[1]).replace(",88", ",52")]
    path = root(ok(work.confirm(work.ready(*pair))))
    question = f"查{selector} K12+010 至 K12+110 的 PCI"
    assert work.c.post(path + "/query", json={"question": question}).status_code == 422
    for label, score in zip(labels, (88, 52)):
        result = ok(work.c.post(path + "/query", json={"question": question, "direction": label}))
        assert result["mean"] == score and result["rows"][0]["direction"] == label
        replay = ok(work.c.post(path + "/query", json={"question": "上一轮 2025 年的 PCI 是多少？"}))
        assert replay["run_id"] == result["run_id"] and replay["actions"] == ["F1"]
    assert ok(work.c.get(path + "/history"))["total"] == 2


def test_numeric_direction_needs_an_explicit_marker_and_preserves_source_scope(work):
    pair = [ROW.replace("上行", "01"), ROW.replace("上行", "02").replace(",88", ",52")]
    path = root(ok(work.confirm(work.ready(*pair))))
    target = "K12+000 至 K12+100 的 PCI"
    for code in ("02方向", "方向02"):
        result = ok(work.c.post(path + "/query", json={"question": f"查{code} {target}"}))
        assert result["mean"] == 52 and result["rows"][0]["direction"] == "02"
        replay = ok(work.c.post(path + "/query", json={"question": f"上一轮{code}的原表在哪？"}))
        assert replay["run_id"] == result["run_id"] and replay["actions"] == ["B4"]
    for question in ("上次01方向的原表在哪？", f"查 02 {target}", f"查01方向和02方向 {target}"):
        assert work.c.post(path + "/query", json={"question": question}).status_code in {409, 422}
    assert ok(work.c.get(path + "/history"))["total"] == 2


def test_alphanumeric_direction_is_a_complete_code_outside_the_station(work):
    rows = [
        ROW.replace("上行", label).replace(",88", f",{score}")
        for label, score in (("A1", 70), ("A10", 61), ("10", 82))
    ]
    path = root(ok(work.confirm(work.ready(*rows))))
    target = "K12+000 至 K12+100 的 PCI"
    for label, score in (("A1", 70), ("A10", 61)):
        result = ok(work.c.post(path + "/query", json={"question": f"查{label} {target}"}))
        assert result["mean"] == score and result["rows"][0]["direction"] == label
    for label in ("A100", "BA10", "A10和A1"):
        assert work.c.post(path + "/query", json={"question": f"查{label} {target}"}).status_code == 422


@pytest.mark.parametrize("label", ["K12", "G2", "S14"])
def test_route_or_incomplete_station_cannot_be_consumed_as_a_direction_code(work, label):
    path = root(ok(work.confirm(work.ready(ROW.replace("上行", label)))))
    request = {"question": f"查 {label} 的 PCI", "direction": label, "route": "G1"}
    assert work.c.post(path + "/query", json=request).status_code == 422
    assert ok(work.c.get(path + "/history"))["total"] == 0


def test_code_binding_does_not_hide_restricted_input_from_the_read_planner(work):
    label = "13800000000"
    path = root(ok(work.confirm(work.ready(ROW.replace("上行", label)))))
    request = {"question": f"查{label}方向的 PCI", "direction": label}
    assert work.c.post(path + "/query", json=request).status_code == 422
    assert ok(work.c.get(path + "/history"))["total"] == 0


def test_follow_up_binds_opened_run_despite_intervening_queries_and_allows_new_scope(work, tmp_path):
    path = root(ok(work.confirm(work.ready(ROW, OTHER))))
    endpoint = path + "/query"
    all_rows = ok(work.c.post(endpoint, json={"year": 2025}))
    fact_id = next(row["id"] for row in all_rows["rows"] if row["pci"] == 0)
    one = ok(work.c.post(endpoint, json={"fact_id": fact_id}))
    assert all_rows["mean"] == 44 and one["mean"] == 0
    with closing(Work(tmp_path)) as other:
        for selected, competing in ((all_rows, {"fact_id": fact_id}), (one, {"year": 2025})):
            opened = ok(work.c.get(path + "/history/" + selected["run_id"]))
            latest = ok(other.c.post(endpoint, json=competing))
            for question, action in (("原表在哪？", "B4"), ("刚才做过哪些操作？", "F1"), ("上次的 PCI", "F1")):
                body = opened["scope"] | {"question": question, "run_id": opened["run_id"]}
                follow = ok(work.c.post(endpoint, json=body))
                assert follow["run_id"] == selected["run_id"] and follow["actions"] == [action]
                assert follow["scope"] == selected["scope"] and follow["mean"] == selected["mean"]
                assert follow["steps"] == selected["steps"] and follow["model_calls"] == 0
                assert follow["original_execution"]["actions"] == ["B1"]
            assert ok(work.c.post(endpoint, json={"question": "原表在哪？"}))["run_id"] == latest["run_id"]
    assert ok(work.c.get(path + "/history"))["total"] == 4
    conflict = {"run_id": all_rows["run_id"], "fact_id": fact_id, "question": "原表在哪？"}
    assert work.c.post(endpoint, json=conflict).status_code == 409
    fresh = ok(work.c.post(endpoint, json={"run_id": one["run_id"], "question": "查 PCI", "year": 2025}))
    assert fresh["run_id"] != one["run_id"] and fresh["scope"] == {"year": 2025}
    assert fresh["mean"] == 44 and ok(work.c.get(path + "/history"))["total"] == 5


def test_run_binding_rejects_foreign_project_version_and_invalid_ids(work):
    first = ok(work.confirm(work.ready(ROW)))
    base = root(first)
    run = ok(work.c.post(base + "/query", json={}))
    other = root(ok(work.confirm(work.ready(ROW))))
    next_version = root(ok(work.confirm(work.ready(OTHER, project_id=first["project_id"]))))
    for path in (other, next_version):
        for question in ("查询 PCI", "原表在哪？", "上次做过什么？"):
            body = {"run_id": run["run_id"], "question": question}
            assert work.c.post(path + "/query", json=body).status_code == 404
        assert ok(work.c.get(path + "/history"))["total"] == 0
    for invalid in ("", "bad", 1, ["a" * 32]):
        assert work.c.post(base + "/query", json={"run_id": invalid}).status_code == 422
    assert work.c.post(base + "/query", json={"run_id": "0" * 32}).status_code == 404
