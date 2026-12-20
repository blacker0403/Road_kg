"""Offline evidence views must identify the exact delivered user turn and level."""
import csv
import hashlib
import json

import pytest


def write(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj,ensure_ascii=False))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def example(run, *, interrupted=False, seq=1, sid=None):
    tag=f"{seq:03d}"
    sid=sid or f"{seq:032x}"
    raw=run/"raw"/tag
    sha=write(run/"inbox"/tag/"visible.json",dict(chat="按方案甲核算。", question="甲", rows=[], material="说明",
                                                 project=f"p{seq}", omitted="不展示的内容"))
    write(raw/"start.json",dict(seq=seq,input_sha=sha,sid=sid))
    turns=[]
    for n, sent in enumerate(["按方案甲核算。","改用方案乙。","保留未知。"],1):
        name=f"turn-{n:02}.json"
        status="interrupted" if interrupted else "ok"
        rows=[{"序号":n}]
        agent=dict(answer="" if interrupted else f"交付{n}", session_id=sid, project_id=f"p{seq}",
                   source_revision="v1", artifacts=[])
        tables=[]
        if not interrupted:
            agent["artifacts"].append(dict(title="计划",row_count=1,preview=rows))
            tables.append(dict(title="计划",rows=rows,sources=["不得投影"],project_id=f"p{seq}",
                               session_id=sid,source_revision="v1"))
        t=dict(n=n, sent=sent, status=status, agent=agent, tables=tables,
               session_hash=hashlib.sha256(json.dumps(sid).encode()).hexdigest())
        digest=write(raw/name,t)
        turns.append(dict(n=n,file=name,status=status,sha=digest,control={"secret":"未交接的条件"}))
        if interrupted:
            break
    write(raw/"result.json",dict(seq=seq,turns=turns))
    return dict(seq=str(seq),level="L1",input_sha=sha)


def test_all_sent_conditions_precede_large_tables_and_use_design_level(tmp_path):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path)
    result=visible_case(tmp_path,design)
    assert result["seq"]==1 and result["level"]=="L1"
    assert result["requests"]==["按方案甲核算。","改用方案乙。","保留未知。"]
    assert [t["sent"] for t in result["turns"]]==result["requests"]
    assert result["turns"][-1]["tables"]==[{"title":"计划","rows":[{"序号":3}]}]
    content=json.dumps(result,ensure_ascii=False)
    assert content.index("改用方案乙")<content.index("交付1")
    assert all(x not in content for x in ("未交接的条件","不得投影","不展示的内容","sid"))


def test_interruption_stays_visible_even_without_delivered_tables(tmp_path):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    case=visible_case(tmp_path,example(tmp_path,interrupted=True))
    assert case["turns"]==[dict(n=1,sent="按方案甲核算。",status="interrupted",answer="",tables=[])]


@pytest.mark.parametrize("issue",["level","swapped","digest","absent","truncated","extra","wrong_session","sequence"])
def test_no_silent_loss_or_mix_of_turns(tmp_path,issue):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path)
    raw=tmp_path/"raw"/"001"
    result=json.loads((raw/"result.json").read_text())
    if issue=="level":
        design["level"]=""
    elif issue=="swapped":
        design["input_sha"]="0"*64
    elif issue=="digest":
        result["turns"][1]["sha"]="1"*64
    elif issue=="absent":
        (raw/"turn-02.json").unlink()
    elif issue=="extra":
        write(raw/"turn-04.json",{})
    elif issue=="sequence":
        result["turns"].reverse()
    elif issue=="wrong_session":
        t=json.loads((raw/"turn-02.json").read_text())
        t["agent"]["session_id"]="other"
        result["turns"][1]["sha"]=write(raw/"turn-02.json",t)
    else:
        result["turns"].pop()
    write(raw/"result.json",result)
    with pytest.raises(ValueError):
        visible_case(tmp_path,design)


def replace_last(run, change):
    raw=run/"raw"/"001"
    result=json.loads((raw/"result.json").read_text())
    last=result["turns"][-1]
    path=raw/last["file"]
    turn=json.loads(path.read_text())
    change(turn)
    last.update(status=turn["status"],sha=write(path,turn))
    write(raw/"result.json",result)


@pytest.mark.parametrize("status",["product_exception","system_timeout"])
def test_worker_error_with_only_session_hash_is_retained_without_an_answer(tmp_path,status):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path)
    replace_last(tmp_path,lambda t:t.update(status=status,agent={"error":"private traceback"},tables=[]))
    case=visible_case(tmp_path,design)
    assert len(case["turns"])==3
    assert case["turns"][-1]==dict(n=3,sent="保留未知。",status=status,answer="",tables=[])
    assert "private traceback" not in json.dumps(case)


@pytest.mark.parametrize("issue",["bad_hash","no_hash","other_sid","answer","table","success","unknown"])
def test_hash_alone_is_not_permission_to_transfer_content(tmp_path,issue):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path)
    def corrupt(t):
        t.update(status="product_exception",agent={})
        if issue!="table":
            t["tables"]=[]
        if issue=="bad_hash":
            t["session_hash"]="0"*64
        elif issue=="no_hash":
            del t["session_hash"]
        elif issue=="other_sid":
            t["agent"]["session_id"]="other"
        elif issue=="answer":
            t["agent"]["answer"]="其他答复"
        elif issue=="success":
            t["status"]="ok"
        elif issue=="unknown":
            t["status"]="other"
    replace_last(tmp_path,corrupt)
    with pytest.raises(ValueError):
        visible_case(tmp_path,design)


@pytest.mark.parametrize("field",["session_id","project_id","source_revision","title","rows","agent_project","hash","extra"])
def test_tables_and_successes_belong_to_this_turn(tmp_path,field):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path)
    def corrupt(t):
        if field=="agent_project":
            t["agent"]["project_id"]="foreign"
        elif field=="hash":
            t["session_hash"]="0"*64
        elif field=="extra":
            t["tables"]*=2
        else:
            t["tables"][0][field]=[{"行":"其他"}] if field=="rows" else "foreign"
    replace_last(tmp_path,corrupt)
    with pytest.raises(ValueError):
        visible_case(tmp_path,design)


def roster(run, issue=None):
    rows=[example(run,seq=i,sid="same" if issue=="session" else None) for i in (1,2)]
    if issue=="sequence":
        rows.reverse()
    elif issue=="duplicate":
        rows[1]["input_sha"]=rows[0]["input_sha"]
    elif issue in ("raw","inbox"):
        (run/issue/"003").mkdir()
    path=run/"roster.csv"
    with path.open("w",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.mark.parametrize("issue",["sequence","duplicate","session","raw","inbox"])
def test_batch_invalid_before_any_output(tmp_path,issue):
    from scripts.agent_v5.review_v5_5_benchmark import export
    dest=tmp_path/"review"
    with pytest.raises(ValueError,match="重复输入" if issue=="duplicate" else None):
        export(tmp_path,roster(tmp_path,issue),dest)
    assert not dest.exists()


def test_complete_batch_order_and_no_overwrite(tmp_path):
    from scripts.agent_v5.review_v5_5_benchmark import export
    sample=roster(tmp_path)
    dest=tmp_path/"review"
    assert export(tmp_path,sample,dest)==(2,6)
    assert [json.loads(p.read_text())["seq"] for p in sorted(dest.iterdir())]==[1,2]
    before={p:p.read_bytes() for p in dest.iterdir()}
    with pytest.raises(FileExistsError):
        export(tmp_path,sample,dest)
    assert all(p.read_bytes()==blob and p.stat().st_mode & 0o777==0o400 for p,blob in before.items())


def test_interrupted_diagnostic_with_explicit_identity_and_no_hash_is_empty_only(tmp_path):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path,interrupted=True)
    replace_last(tmp_path,lambda t:t.pop("session_hash"))
    assert visible_case(tmp_path,design)["turns"][0]["status"]=="interrupted"
    replace_last(tmp_path,lambda t:t["agent"].update(answer="不得当作正式答复"))
    with pytest.raises(ValueError):
        visible_case(tmp_path,design)


@pytest.mark.parametrize("status",["empty_output","system_timeout"])
def test_worker_with_bound_identity_keeps_actual_delivery_and_failure_status(tmp_path,status):
    from scripts.agent_v5.review_v5_5_benchmark import visible_case
    design=example(tmp_path)
    answer="" if status=="empty_output" else "超时前的结果"
    def update(t):
        t["status"]=status
        t["agent"]["answer"]=answer
    replace_last(tmp_path,update)
    last=visible_case(tmp_path,design)["turns"][-1]
    assert last["status"]==status and last["answer"]==answer and last["tables"]
