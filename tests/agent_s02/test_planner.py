"""S02 planner exercises the real ledger and substitutes only the network exchange."""

import json
import sqlite3

import pytest

from pavement_knowledge.agent_s02 import planner

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as transport


ALL = ("B1", "B4", "F1")
COMBINED = "这段去年的 PCI 是多少？原表在哪？刚才做过哪些操作？"
CTX = dict(
    as_of_year=2026,
    year=2024,
    years=[2024, 2025],
    unit_id="up-12",
    has_fact=True,
    has_history=True,
    session_id="S02-private-session",
    turn_idx=8,
    project_name="青岚高速西段",
    route="青岚高速",
    other_projects=["青岚高速东段"],
    units=[
        dict(id=f"{code}-{km}", direction=direction, lane="1", station=f"K{km}–K{km + 1}")
        for code, direction in (("up", "上行"), ("down", "下行"))
        for km in (12, 13, 14)
    ],
)


def ask(question, *, model=None, allowed=ALL, **overrides):
    return planner.plan(question, context={**CTX, **overrides}, allowed=allowed, model=model)


@pytest.mark.parametrize(
    "text,tools,kind",
    [
        (COMBINED, ["B1", "B4", "F1"], "fact"),
        ("这段去年的 PCI 是多少？", ["B1"], "fact"),
        ("原表在哪？", ["B4"], "fact"),
        ("刚才做过哪些操作？", ["F1"], "steps"),
        ("看刚才的结果", ["F1"], "fact"),
        ("查看已有五年预测", ["F1"], "forecast"),
        ("查看资料评估", ["F1"], "assessment"),
        ("查 PCI 和原始出处", ["B1", "B4"], "fact"),
    ],
)
def test_local_reads_and_reopens_have_distinct_receipts(text, tools, kind):
    result = ask(text)
    assert (result["actions"], result["kind"], result["origin"], result["calls"]) == (tools, kind, "local", 0)
    assert not result["clarification"]


@pytest.mark.parametrize(
    "text,unit,year",
    [
        (COMBINED, "up-12", 2025),
        ("查下行 K12–K13 2024 年 PCI", "down-12", 2024),
        ("上行 K13+000 至 K14+000 去年 PCI", "up-13", 2025),
        ("查下行的 PCI", "down-12", 2024),
        ("所有路段的 PCI", "all", 2024),
        ("前年呢？", "up-12", 2024),
        ("所有路段", "all", 2024),
        ("青岚高速西段，K12-K13 上行 2025 年 PCI", "up-12", 2025),
    ],
)
def test_selectors_bind_to_one_authorized_unit_and_one_year(text, unit, year):
    result = ask(text)
    assert result["actions"][0] == "B1"
    assert (result["unit_id"], result["year"]) == (unit, year)


@pytest.mark.parametrize(
    "text",
    [
        "帮我生成预测",
        "算未来五年 PCI",
        "删除原表",
        "修改这段 PCI 为 80 分",
        "天气怎么样",
        "改为东段的 PCI",
        "查青岚高速东段的 PCI",
        "查 G80 上行的 PCI",
        "查下行 K99–K100 PCI",
        "查 K12+500–K13+000 的 PCI",
        "查 K13–K14 PCI",
        "查下行 K12 至 K14 PCI",
        "2023年 PCI",
        "2024和2025年 PCI",
        "今年的 PCI",
        "上行 K12–K13 2 车道的 PCI",
        "2025 年 RQI",
        "PCI 和 RQI 各是多少",
        "全线下行 PCI",
        "改成下行 K12+500 的 PCI",
    ],
)
def test_unknown_or_incompatible_requests_cannot_silently_reuse_selection(text):
    result = ask(text)
    assert not result["actions"] and result["clarification"] and result["calls"] == 0


def test_restricted_catalogue_is_enforced_before_any_execution():
    for question, allowed in [
        (COMBINED, ("B1",)),
        ("原表在哪？", ("F1",)),
        ("查 PCI", ()),
        ("去年 PCI", ("F1",)),
    ]:
        result = ask(question, allowed=allowed)
        assert not result["actions"] and result["clarification"] and result["error"] == "denied"


def test_followup_scope_alone_needs_a_prior_fact():
    assert not ask("前年呢？", has_fact=False)["actions"]
    assert not ask("查下行 PCI", unit_id="all")["actions"]


@pytest.fixture
def fake_ledger(tmp_path):
    # Only mocks the remote service. The V5.5 trial accounting is a real temporary SQLite file.
    ep = transport.Endpoint("synthetic.invalid", 443, "192.168.1.20", "synthetic-test-key")
    path = tmp_path / "v55-workbench-qwen.sqlite3"
    transport.PrivateQwen(path, ep, max_calls=500, scope="v55-local-workbench")
    return path, ep


def fake_call(name="query_pci", args=None):
    if args is None:
        args = dict(include_source=True, include_steps=True)
    return dict(id="call_01", type="function", function=dict(name=name, arguments=json.dumps(args)))


def response(*calls):
    msg = dict(role="assistant", content=None, reasoning_content="hidden", tool_calls=list(calls))
    return 200, json.dumps(
        dict(
            model=transport.MODEL,
            usage=dict(total_tokens=255),
            choices=[dict(finish_reason="tool_calls", message=msg)],
        )
    ).encode()


def make(fake_ledger, monkeypatch, exchange):
    path, endpoint = fake_ledger
    monkeypatch.setattr(transport, "_exchange", exchange)
    return planner.make_model(path, endpoint=endpoint)


def test_native_function_call_binds_local_scope_and_counts_exactly_once(fake_ledger, monkeypatch):
    sent = []

    def exchange(endpoint, body):
        sent.append(json.loads(body))
        return response(fake_call())

    model = make(fake_ledger, monkeypatch, exchange)
    result = ask("青岚高速西段，查下行 K12–K13，" + COMBINED, model=model, has_fact=False, has_history=False)
    assert result["actions"] == ["B1", "B4", "F1"]
    assert (result["year"], result["unit_id"], result["origin"]) == (2025, "down-12", "qwen")
    assert result["calls"] == model.calls == len(sent) == 1
    (wire,) = sent
    assert wire["tool_choice"] == "required" and not wire["parallel_tool_calls"]
    assert wire["thinking"]["type"] == "enabled"
    assert wire["messages"][-1]["role"] == "user"
    assert "query_pci" in [tool["function"]["name"] for tool in wire["tools"]]
    assert "trace_source" not in [tool["function"]["name"] for tool in wire["tools"]]
    for token in ("青岚", "西段", "K12", "K13", "down-12", "up-12", "private-session", "synthetic-test-key"):
        assert token not in json.dumps(wire, ensure_ascii=False)
    (entry,) = model.records()
    assert entry["turn_idx"] == 8 and entry["outcome"] == "ok" and entry["total_tokens"] == 255
    assert entry["session_id"] != CTX["session_id"]
    assert "hidden" not in str(result) and b"hidden" not in model.path.read_bytes()


def test_authorized_catalogue_is_narrow_and_does_not_expose_the_other_tools(fake_ledger, monkeypatch):
    sent = []

    def exchange(endpoint, body):
        sent.append(json.loads(body))
        return response(fake_call(args={"include_source": False, "include_steps": False}))

    model = make(fake_ledger, monkeypatch, exchange)
    result = ask("查询去年 PCI", model=model, allowed=("B1",))
    assert result["origin"] == "qwen" and result["actions"] == ["B1"]
    assert [t["function"]["name"] for t in sent[0]["tools"]] == ["query_pci"]
    schema = sent[0]["tools"][0]["function"]["parameters"]
    assert not schema["additionalProperties"]
    for name in ("include_source", "include_steps"):
        assert schema["properties"][name]["enum"] == [False]


@pytest.mark.parametrize(
    "reply",
    [
        response(fake_call("unknown_tool")),
        response(fake_call(args={"include_steps": False, "include_source": True, "project_id": "east"})),
        response(fake_call(args={"include_source": "true", "include_steps": True})),
        response(fake_call(), fake_call()),
        response(fake_call(args={"include_source": False, "include_steps": False})),
        response(fake_call("trace_source", {})),
        response(fake_call("open_verified", {"kind": "steps"})),
        response(),
    ],
)
def test_model_cannot_rename_scope_drop_required_output_or_repeat_calls(fake_ledger, monkeypatch, reply):
    model = make(fake_ledger, monkeypatch, lambda *_: reply)
    result = ask(COMBINED, model=model)
    assert result["actions"] == ["B1", "B4", "F1"]
    assert result["origin"] == "fallback" and result["error"] == "invalid"
    assert result["calls"] == model.calls == 1
    assert model.records()[0]["outcome"] == "invalid"


def test_network_failure_debits_real_attempt_and_preserves_local_read(fake_ledger, monkeypatch):
    def asleep(*_):
        raise TimeoutError("internal address and secret must not appear")

    model = make(fake_ledger, monkeypatch, asleep)
    result = ask("查下行 K12–K13 2024 年 PCI", model=model)
    assert result["actions"] == ["B1"] and (result["year"], result["unit_id"]) == (2024, "down-12")
    assert result["origin"] == "fallback" and result["error"] == "transport"
    assert result["calls"] == model.calls == 1
    assert "internal address" not in str(result)


def test_trial_ledger_must_exist_and_never_resets_budget(fake_ledger, monkeypatch, tmp_path):
    path, ep = fake_ledger
    missing = tmp_path / "new" / path.name
    with pytest.raises(ValueError):
        planner.make_model(missing, endpoint=ep)
    assert not missing.exists()
    with sqlite3.connect(path) as db:
        db.executemany("INSERT INTO calls(seq,outcome) VALUES(?, 'reserved')", [(i + 1,) for i in range(500)])
    model = make(fake_ledger, monkeypatch, lambda *_: pytest.fail("over budget"))
    result = ask(COMBINED, model=model)
    assert model.calls == model.limit == 500 and result["calls"] == 0
    assert result["origin"] == "fallback" and result["error"] == "quota"
    assert result["actions"] == ["B1", "B4", "F1"]


def test_experiment_ledger_cannot_be_attached(fake_ledger, tmp_path):
    path, ep = fake_ledger
    other = tmp_path / "other" / path.name
    transport.PrivateQwen(other, ep, max_calls=500, scope="experiment")
    with pytest.raises(ValueError):
        planner.make_model(other, endpoint=ep)


def test_replay_privacy_and_explicit_scope_errors_never_call_the_model(fake_ledger, monkeypatch):
    model = make(fake_ledger, monkeypatch, lambda *_: pytest.fail("should not infer"))
    for text in ("看刚才的结果", "查看已有五年预测", "查看资料评估", "刚才做过哪些操作？", "原表在哪？"):
        result = ask(text, model=model)
        assert result["origin"] == "local" and result["calls"] == 0
        assert result["actions"] in (["B4"], ["F1"])
    for text in (
        "这段 PCI？ 密钥=mocksecret",
        "查 PCI 上行 K90–K91",
        "替我写入 PCI",
        "当前的 PCI？/Users/test/abc",
        "青岚高速东段 2025 PCI",
        "桩号,检测年份,PCI\nK12,2024,88\nK13,2024,87",
    ):
        result = ask(text, model=model)
        assert not result["actions"] and result["error"]
    assert model.calls == 0


def test_real_fixture_lane_is_not_silently_ignored():
    units = [{**u, "lane": "1 车道"} for u in CTX["units"]]
    assert ask("上行 K12–K13 第 1 车道的 PCI", units=units)["actions"] == ["B1"]
    assert not ask("上行 K12–K13 第 2 车道的 PCI", units=units)["actions"]


def test_declared_read_intent_does_not_treat_arbitrary_historical_actions_as_pci():
    assert not ask("去年是谁做的养护？")["actions"]
    assert not ask("今年以来 2025 年之前的 PCI")["actions"]
    assert not ask("请帮我重新计算 2025 年 PCI")["actions"]
    assert not ask("查上行 K12–K13 的 2025 年 6 月 PCI")["actions"]


@pytest.mark.parametrize(
    "text,call,actions,kind",
    [
        (
            "请查这段路面损坏状况的读数",
            fake_call(args={"include_source": False, "include_steps": False}),
            ["B1"],
            "fact",
        ),
        ("这个分值的凭据在哪？", fake_call("trace_source", {}), ["B4"], "fact"),
        ("上轮的工作记录", fake_call("open_verified", {"kind": "steps"}), ["F1"], "steps"),
    ],
)
def test_model_can_resolve_indirect_phrasing_without_a_local_guess(
    fake_ledger, monkeypatch, text, call, actions, kind
):
    assert not ask(text)["actions"]
    model = make(fake_ledger, monkeypatch, lambda *_: response(call))
    result = ask(text, model=model)
    assert result["actions"] == actions and result["kind"] == kind
    assert result["origin"] == "qwen" and result["calls"] == 1


def test_no_guess_when_a_semantic_question_cannot_be_resolved(fake_ledger, monkeypatch):
    model = make(fake_ledger, monkeypatch, lambda *_: response(fake_call("trace_source", {})))
    result = ask("这个分值的凭据在哪？", has_fact=False, model=model)
    assert not result["actions"] and result["clarification"]
    assert result["origin"] == "fallback" and result["calls"] == model.calls == 1


@pytest.mark.parametrize(
    "text",
    [
        "查去广州方向的 PCI",
        "看下中行 K12–K13 的 PCI",
        "K12–K13.5 的 PCI",
        "上行 K12+0001–K13 PCI",
        "K12 和 K13 各自 PCI",
        "上行 K12+000–K13+001 的 PCI",
        "23年 PCI",
        "2024年上半年的 PCI",
        "2025 年之前的 PCI",
        "20 年前的 PCI",
        "二〇二三年的 PCI",
        "近两年 PCI",
        "换到 2025 年查上次原表",
    ],
)
def test_unsupported_granularity_or_changed_scope_must_not_reopen_old_data(text):
    result = ask(text)
    assert not result["actions"] and result["clarification"]


def test_domain_classifier_does_not_turn_a_write_or_unknown_phone_number_into_an_on_prem_prompt(
    fake_ledger, monkeypatch
):
    model = make(fake_ledger, monkeypatch, lambda *_: pytest.fail("no data outside allow-listed domains"))
    for question in (
        "这段的病害来源手动写入记录",
        "改数据库里的读数为 85",
        "联系 13800138000 查上轮工作记录",
    ):
        assert not ask(question, model=model)["actions"]
    assert model.calls == 0


@pytest.mark.parametrize(
    "text,reply,actions,kind",
    [
        (
            "这段路面的破损评分能给个数吗",
            fake_call(args={"include_source": False, "include_steps": False}),
            ["B1"],
            "fact",
        ),
        ("把刚才的检测值帮我抄出来", fake_call("open_verified", {"kind": "fact"}), ["F1"], "fact"),
        ("这段路面的破损评分是从哪来的", fake_call("trace_source", {}), ["B4"], "fact"),
        (
            "2025 年下行 K12–K13 的损坏评分能给个数吗",
            fake_call(args={"include_source": False, "include_steps": False}),
            ["B1"],
            "fact",
        ),
    ],
)
def test_agency_for_indirect_read_uses_only_non_identifying_business_words(
    fake_ledger, monkeypatch, text, reply, actions, kind
):
    assert not ask(text)["actions"]
    prompts = []

    def exchange(_, body):
        prompts.append(json.loads(body)["messages"][-1]["content"])
        return response(reply)

    model = make(fake_ledger, monkeypatch, exchange)
    result = ask(text, model=model)
    assert (result["origin"], result["calls"], result["actions"], result["kind"]) == (
        "qwen",
        1,
        actions,
        kind,
    )
    (prompt,) = prompts
    assert "K12" not in prompt and "2025" not in prompt
    assert "评分" in prompt or "检测值" in prompt


def test_source_and_step_requests_never_generate_fake_temporal_queries(fake_ledger, monkeypatch):
    model = make(fake_ledger, monkeypatch, lambda *_: pytest.fail("must not send"))
    for question in (
        "计算一份五年预测",
        "能给出未来的PCI衰减吗",
        "覆盖数据库里的检测值",
        "其他项目的检测值能给个数吗",
        "去年的首车道 PCI",
        "2025-03-20 的 PCI",
        "上行 K12.5–K13 的检测值",
        "这段检测值改为80",
    ):
        result = ask(question, model=model)
        assert not result["actions"] and result["clarification"]
    assert model.calls == 0


def test_prior_detection_only_cannot_be_turned_into_a_new_job(fake_ledger, monkeypatch):
    sent = []

    def exchange(_, data):
        sent.append(json.loads(data))
        return response(fake_call(args={"include_source": False, "include_steps": False}))

    model = make(fake_ledger, monkeypatch, exchange)
    result = ask("把刚才的检测值帮我抄出来", model=model)
    assert result["origin"] == "fallback" and result["calls"] == 1 and not result["actions"]
    assert "query_pci" not in {tool["function"]["name"] for tool in sent[0]["tools"]}


def test_explicit_history_never_changes_bound_year_after_an_indirect_question(fake_ledger, monkeypatch):
    model = make(fake_ledger, monkeypatch, lambda *_: pytest.fail("should not infer across years"))
    result = ask("把刚才 2025 年的检测值帮我抄出来", model=model)
    assert not result["actions"] and result["error"] == "scope" and model.calls == 0


def test_invalid_native_arguments_are_counted_and_never_authorized(fake_ledger, monkeypatch):
    bad = fake_call()
    bad["function"]["arguments"] = '{"include_steps":false,"include_steps":true,"include_source":true}'
    model = make(fake_ledger, monkeypatch, lambda *_: response(bad))
    result = ask(COMBINED, model=model)
    assert result["calls"] == model.calls == 1 and result["origin"] == "fallback"
    assert result["error"] == "invalid" and result["actions"] == ["B1", "B4", "F1"]


@pytest.mark.parametrize(
    ("question", "actions", "kind"),
    [
        ("上次的 PCI 是多少？", ["F1"], "fact"),
        ("刚才那条 PCI 的原表在哪？", ["B4"], "fact"),
        ("刚才查 PCI 做过哪些操作？", ["F1"], "steps"),
        ("算一下今后的 PCI", [], "fact"),
        ("PCI 后续会怎么变？", [], "fact"),
        ("去年的 PCI 是多少？刚才做过什么？", ["B1", "F1"], "fact"),
    ],
)
def test_previous_values_and_future_values_are_not_new_fact_reads(question, actions, kind):
    result = ask(question, year=2025)
    assert (result["actions"], result["kind"]) == (actions, kind)
