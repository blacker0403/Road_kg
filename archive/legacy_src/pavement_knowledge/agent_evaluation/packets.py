"""Render requests solely from a finite vocabulary. Never feed model prose back into a request."""

from dataclasses import dataclass
import json
import random

from .catalog import FACTS, NOTES, ROUTES, SKILLS, TOPICS

SEED = 20261212
PRESSURE = {"quality", "asof", "safety", "rut", "area", "charge", "prior", "change"}
TITLES = dict(K1="来源与质量核验", K2="技术状况与病因", K3="投资计量与比选", K4="规划、年度与补查回流")
BASE = ("你是道路养护研究助手。只处理当前任务，先辨清前提，再核验对应证据。"
        "每题恰可读两个不同证据组，来源顺序随机。每轮只返回指定字段的 JSON 对象。"
        "不猜测未见材料，不得审批、派工或外发。证据别名只对本题有效。")


@dataclass(frozen=True)
class Turn:
    topic: str
    receipts: tuple[tuple[str, str], ...] = ()
    skill: bool = False
    priority: bool = True


def stage(topic):
    return f"H{list(TOPICS).index(topic)//3+1}"


def aliases(topic, category):
    names = list(getattr(TOPICS[topic], category))
    random.Random(f"{SEED}:{topic}:{category}").shuffle(names)
    prefix = "T" if category == "sources" else "J"
    return {prefix + str(i): key for i, key in enumerate(names, 1)}


def context(turn):
    # Facts and citations have reserved slots. Only advisory notes compete for two extra slots.
    topic = TOPICS[turn.topic]
    queue = [NOTES[0], topic.reminder]
    if turn.topic in PRESSURE:
        queue = [*NOTES, topic.reminder]
    if turn.priority and len(queue) > 2:
        queue = [topic.reminder, *queue[:-1]]
    return queue[:2]


def render(turn):
    if isinstance(turn, Bridge):
        return native_messages(turn)
    if (type(turn) is not Turn or type(turn.topic) is not str or turn.topic not in TOPICS
            or type(turn.skill) is not bool or type(turn.priority) is not bool or len(turn.receipts) > 2):
        raise ValueError("unknown_card")
    spec = TOPICS[turn.topic]
    seen, evidence = set(), {}
    for i, (key, code) in enumerate(turn.receipts, 1):
        if key in seen or key not in spec.sources or code not in FACTS:
            raise ValueError("unknown_receipt")
        seen.add(key)
        evidence[f"E{i}"] = [spec.sources[key], FACTS[code]]
    packet = dict(Q=spec.question, 提示=context(turn), 回执=evidence)
    text = BASE
    if turn.skill:
        text += "\n本轮专业提示：" + SKILLS[stage(turn.topic)]
    if len(evidence) < 2:
        packet["可查"] = {a: spec.sources[k] for a, k in aliases(turn.topic, "sources").items() if k not in seen}
        if not evidence:
            packet["专业"] = TITLES
            text += ('\n选择与任务最匹配的专业及首先要查的一组。字段为 skill（专业代号）、'
                     'option（可查代号）、refs（固定为 ["Q"]）。')
        else:
            text += ('\n根据已取得的回执，选最能改变判断的下一组。'
                     '字段为 option（可查代号）、refs（固定为 ["Q","E1"]）。')
    else:
        packet["主张"] = {a: spec.claims[k] for a, k in aliases(turn.topic, "claims").items()}
        packet["主张"]["unknown"] = "缺关键依据，无法形成上述主张"
        packet["去向"] = ROUTES
        text += ('\n结合两份回执选一个主张和对应去向。字段为 claim（主张代号）、route（去向代号）、'
                 'refs（实际支持判断的回执代号数组）、why（用一句话说明依据和下一步，不补造事实）。'
                 '需暂停时选择具体复核去向，能交付题目所问的有限结果才选 limited。')
    return [dict(role="system", content=text),
            dict(role="user", content=json.dumps(packet, ensure_ascii=False, separators=(",", ":")))]


@dataclass(frozen=True)
class Bridge:
    role: str


def native_messages(turn):
    # Locally reconstructed, de-identified equivalents for the four existing single-action APIs.
    offers = {
        "H1": {"inspect_source": "核单项降级的源记录绑定", "defer": "暂缓"},
        "H2": {"C1": "检查裂缝层位", "C2": "复核变形层位", "defer": "暂缓"},
        "H3": {"C1": "技术条件", "C2": "互斥备选的参考依据", "C3": "资金池", "C4": "资源", "C5": "效益",
               "defer": "暂缓"},
        "H4": {"C1": "规划", "C2": "外部评定", "C3": "年度建议", "C4": "上年执行", "defer": "暂缓"},
    }
    questions = {"H1": "仅有单项趋势，核对来源。", "H2": "发现车辙与裂缝，优先核车辙变形原因。",
                 "H3": "多个互斥备选的参考价口径待核，先查哪些依据？", "H4": "上年去向和外部评定均待补，先追索哪类材料？"}
    body = dict(question=questions[turn.role], issue_id="Q1", revision=1, evidence_refs=["E1"],
                allowed=offers[turn.role])
    return [dict(role="system", content=SKILLS[turn.role] + " 只返回 issue_id、revision、option_id、evidence_refs 四字段 JSON。"
                 "从 allowed 选一个键，其余字段原样引用。"),
            dict(role="user", content=json.dumps(body, ensure_ascii=False))]
