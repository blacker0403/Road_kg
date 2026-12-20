"""Scope, arithmetic, published artifacts and revision identity must agree."""
from copy import deepcopy

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.private_qwen import Decision

_DATA = """行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,PCI
摘1,2030,S901,下行,A,100,200,100,沥青,93
摘2,2031,S901,下行,A,100,200,100,沥青,92
摘3,2032,S901,下行,A,100,200,100,沥青,90
"""
_FORM="""各方案互斥，经费上限75万元。
代号 | 候选工作 | 行号 | 资源·经费(万元) | 效果·调查长度(米) | 负担·占用(人日)
A | 归档复核 | 摘1 | 20 | 45 | 3
B | 支撑检查 | 摘2 | 52 | 100 | 9
C | 外委实测 | 摘3 | 61 | 120 | 11"""


class Model:
    def __init__(self):
        self.inputs = []

    def decide(self, context, sid, turn):
        self.inputs.append(deepcopy(context))
        return Decision(outcome="answer",explanation="请核对结果表。",question="",axis="资源" if "比较维度" in context else "")


def _session(tmp_path):
    a=Assistant(tmp_path/"app", client=Model())
    project=a.import_project("demo.csv",_DATA.encode(),"合成演练","m")["project_id"]
    a.add_material(project,"合成工作单.md",_FORM.encode())
    return a,a.create_session(project)


def test_runtime_updates_scope_without_changing_the_series_to_one_year(tmp_path):
    a,sid=_session(tmp_path)
    def pairs(q):
        x=a.chat(q,session_id=sid)
        return [(r["参照年"],r["年份"],r["本期减参照分"]) for t in x["artifacts"] for r in t["preview"]
                if r.get("核查项")=="参照年对照"]
    assert pairs("以2032年为基准，向前追溯PCI，是否存在突变？")==[(2032,2030,3),(2032,2031,2)]
    assert pairs("参照年改为2031年。")==[(2031,2030,1)]
    assert pairs("撤销上次修改。")==[(2032,2030,3),(2032,2031,2)]
    assert pairs("只查2031年。")==[]


def test_superseded_financial_view_is_not_selected_or_replayed_as_current(tmp_path):
    a,sid=_session(tmp_path)
    w,m="工作单与情景试算","可行方案分项差距"
    def ask(q):
        x=a.chat(q,session_id=sid)
        return {t["title"]:a.artifact(t["artifact_id"],sid)["rows"] for t in x["artifacts"]}
    first=ask("请按随件比较互斥候选方案，效果优先。")
    assert first[w][-1]["目标优选"]
    pending=ask("若选C方案还要追加协调费。")
    assert pending[w][-1]["余量"] is None and pending[m][-1]["资源距最优"] is None
    assert pending[w][1]["目标优选"]
    assert m not in ask("共同作业窗口缩短，请重新比较。")
    assert ask("撤销上次变更。")[w]==pending[w]
    assert ask("方案C协调费为10万元。")[w][-1]["余量"]==4
    assert ask("恢复原始条件。")[w]==first[w]
    assert len(a.client.inputs)==6 and "支撑检查" not in str(a.client.inputs)
    assert len(Assistant(tmp_path/"app").session(sid)["turns"])==6
