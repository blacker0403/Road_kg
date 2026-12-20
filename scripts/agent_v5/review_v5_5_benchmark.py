"""Project only delivered turns for local review. Never run a model or infer a grade."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path


def _require(ok, label):
    if not ok:
        raise ValueError(f"复核材料不一致，{label}")


def _read(path, digest=None):
    _require(path.is_file() and not path.is_symlink(), path.name)
    blob=path.read_bytes()
    if digest is not None:
        _require(hashlib.sha256(blob).hexdigest()==digest, path.name)
    return json.loads(blob)


def _delivery(turn, sid, project, tag):
    agent=turn["agent"]
    status=turn["status"]
    session_hash=hashlib.sha256(json.dumps(sid,ensure_ascii=False).encode()).hexdigest()
    _require(isinstance(agent,dict) and status in
             ("ok","interrupted","product_exception","system_timeout","empty_output"),tag+" 回执状态")
    tables=turn.get("tables",[])
    artifacts=agent.get("artifacts",[])
    if status=="interrupted":
        # A diagnostic interruption marker cannot carry a delivered reply.
        _require(turn.get("session_hash",session_hash)==session_hash and
                 agent.get("session_id")==sid and agent.get("project_id")==project and
                 agent.get("answer")=="" and not tables and not artifacts,tag+" 中断记录")
        return "",[]
    _require(turn.get("session_hash")==session_hash,tag+" 会话摘要")
    if status in ("product_exception","system_timeout") and "session_id" not in agent:
        # Worker exceptions may only have a hashed session and a private traceback.
        _require(agent.get("project_id",project)==project and not agent.get("answer") and
                 not tables and not artifacts,tag+" 异常附带未绑定交付")
        return "",[]
    _require(agent.get("session_id")==sid and agent.get("project_id")==project,tag+" 会话或项目")
    answer=agent.get("answer")
    _require(isinstance(answer,str) and (status!="ok" or answer.strip()),tag+" 缺少答复")
    _require(isinstance(tables,list) and isinstance(artifacts,list) and
             len(tables)==len(artifacts),tag+" 表格回执数量")
    delivered=[]
    for table,receipt in zip(tables,artifacts,strict=True):
        _require(table.get("session_id")==sid and table.get("project_id")==project and
                 table.get("source_revision") is not None and
                 table["source_revision"]==agent.get("source_revision"),tag+" 表格来源")
        rows=table.get("rows")
        _require(isinstance(rows,list) and receipt.get("row_count")==len(rows) and
                 receipt.get("preview")==rows[:8] and isinstance(table.get("title"),str) and
                 receipt.get("title")==table["title"],tag+" 表格回执")
        delivered.append(dict(title=table["title"],rows=rows))
    return answer,delivered


def visible_case(run, design, *, _sessions=None):
    """Put the whole user trajectory before any long table. Omit controller metadata."""
    seq=int(design["seq"])
    tag=f"{seq:03d}"
    _require(seq>0 and design.get("level") in ("L1","L2","L3"),tag+" 题号或难度")
    raw=run/"raw"/tag
    inbox=run/"inbox"/tag
    _require(not any(p.is_symlink() for p in (raw,raw.parent,inbox,inbox.parent)),tag+" 目录链接")
    start=_read(raw/"start.json")
    result=_read(raw/"result.json")
    _require(start["seq"]==result["seq"]==seq and start["input_sha"]==design["input_sha"],tag)
    visible=_read(inbox/"visible.json",design["input_sha"])
    sid=start.get("sid")
    project=visible.get("project")
    _require(isinstance(sid,str) and sid and isinstance(project,str) and project,tag+" 会话或项目为空")
    if _sessions is not None:
        _require(sid not in _sessions,tag+" 重复会话")
        _sessions.add(sid)
    records=result["turns"]
    expected={f"turn-{n:02}.json" for n in range(1,len(records)+1)}
    _require(records and {p.name for p in raw.glob("turn-*.json")}==expected,tag+" 轮次缺失或多出")
    turns=[]
    for n,record in enumerate(records,1):
        name=f"turn-{n:02}.json"
        _require(record["n"]==n and record["file"]==name,tag+" 轮次顺序")
        t=_read(raw/name,record["sha"])
        _require(t["n"]==n and t["status"]==record["status"] and
                 (t["status"]=="ok" or n==len(records)),tag+" 轮次或状态")
        _require(isinstance(t["sent"],str) and t["sent"].strip() and
                 (n>1 or t["sent"]==visible["chat"]), tag+" 送达委托")
        answer,tables=_delivery(t,sid,project,tag)
        turns.append(dict(n=n,sent=t["sent"],status=t["status"],answer=answer,tables=tables))
    return dict(seq=seq,level=design["level"],requests=[t["sent"] for t in turns],
                question=visible["question"],material=visible["material"],rows=visible["rows"],turns=turns)


def export(run: Path, sample: Path, out: Path):
    with sample.open(encoding="utf-8-sig",newline="") as f:
        design=list(csv.DictReader(f))
    numbers=list(range(1,len(design)+1))
    _require(numbers and [int(r["seq"]) for r in design]==numbers,"抽样次序")
    for folder in (run/"raw",run/"inbox"):
        _require(folder.is_dir() and not folder.is_symlink() and
                 {p.name for p in folder.iterdir()}=={f"{i:03d}" for i in numbers},folder.name+" 目录")
    _require(len({r["input_sha"] for r in design})==len(design),"重复输入")
    sessions=set()
    cases=[visible_case(run,r,_sessions=sessions) for r in design]
    out.mkdir(mode=0o700,exist_ok=False)
    for case in cases:
        dest=out/f"{case['seq']:03d}.json"
        with dest.open("x",encoding="utf-8") as file:
            json.dump(case,file,ensure_ascii=False,allow_nan=False)
        dest.chmod(0o400)
    return len(cases),sum(len(c["turns"]) for c in cases)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("run","sample","out"):
        parser.add_argument("--"+arg,type=Path,required=True)
    count,turns=export(**vars(parser.parse_args()))
    print(f"已导出 {count} 题、{turns} 轮，仅供本地复核。")
