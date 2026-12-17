"""Trusted runtime facts for capability questions, independent of engineering execution."""
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from .planning_inputs import (FACTS, LCCA, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI, is_identity_question)
from .registry import parameter_model
from .decision_loop_v1 import REVIEW
from .config_v5 import CONFIG, RuntimeCapabilities
from .llm_client_v5 import TOOL_GUIDANCE, _spec, identity_reply, scoped_tool_contracts
from .verifier_v5 import _UNIT

_OVERVIEW = {SEARCH: "检索规范和工法依据", FACTS: "核对检测与养护记录", SCREEN: "筛查工法适用性",
             VOI: "安排补测", PREDICT: "预测路况", SMAA: "比较养护优先级", LCCA: "估算全寿命周期费用",
             SOLVE: "按预算试排并比较方案", REVIEW: "自主分析养护目标、调整方案并追查缺口"}
_ORDINAL = re.compile(r"第\s*(\d+|[一二三四五六七八九十]+)\s*(?:个|项|种)")
_DIGITS = "零一二三四五六七八九"
_IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", re.ASCII)


def catalog_position(text, memory):
    if not (match := _ORDINAL.search(text)):
        return None
    if "工具" not in text:
        if memory.active_topic != "capabilities" or not memory.referents.last_catalog:
            return None
        tail = text[match.end():].strip(" 。？?!！")
        if tail and not tail.startswith(("呢", "怎么", "如何", "的用途")):
            return None
    value = match[1]
    if value.isdecimal():
        return int(value)
    tens, sep, ones = value.partition("十")
    if len(tens) > 1 or len(ones) > 1 or "十" in ones:
        return 0
    if not sep:
        return _DIGITS.index(value)
    return (10 * _DIGITS.index(tens or "一")) + _DIGITS.index(ones or "零")


def requested_topics(message, memory, mode, proposed=(), help_tool=None):
    """Use structured topics first. Keep offline and older untagged replies usable."""
    topics = list(proposed)
    text = message.lower().replace("tools", "工具").replace("tool", "工具")
    named = any(k in text for k in TOOL_GUIDANCE)
    if "参数" in text and (named or "工具" in text or help_tool or
                         memory.active_topic == "capabilities" and memory.referents.last_help_tool
                         and text.startswith(("它", "这个", "参数"))):
        topics.append("parameters")
    if help_tool and "parameters" not in topics:
        topics.append("usage")
    if any(is_identity_question(part) for part in re.split(r"[，,。？?!！]", text)):
        topics.append("identity")
    if mode == "capabilities" and ("工具" not in text or "模式" in text):
        topics.append("profiles")
    if any(word in text for word in ("有什么功能", "哪些功能", "哪些能力", "能做什么", "能干什么")):
        topics.append("overview")
    if catalog_position(text, memory) is not None:
        topics = [t for t in topics if t != "tools"]
        topics.append("usage")
    elif "工具" in text or named:
        before, _, after = text.rpartition("工具")
        if (any(word in before for word in ("哪些", "列出", "有什么", "多少"))
                or after.strip().startswith(("清单", "有哪些", "有什么", "有多少"))):
            topics.append("tools")
        elif any(word in text for word in ("怎么用", "怎么使用", "如何使用")):
            topics.append("usage")
    if "parameters" in topics or help_tool:
        topics = [t for t in topics if t != "tools"]
    return list(dict.fromkeys(topics))


_PARAMETER_NOTES = {
    "query": "检索问题，写明病害、工法及关注条件",
    "top_k": "排名返回条数上限",
    "char_budget": "证据原文总字符预算，超额的整条证据会跳过",
    "route_ids": "分析路线的编号列表",
    "segment_ids": "限定分析单元",
    "as_of_year": "分析截止年份",
    "limit": "返回记录的条数上限",
}


def parameter_help(name, registry):
    schema = parameter_model(registry.tools[name]).model_json_schema()
    required = set(schema.get("required", ()))
    lines = [f"**{name} 的调用参数**"]
    for key, field in schema["properties"].items():
        kind = _spec(field)
        kind = {"str": "字符串", "int>0": "正整数", "num>0": "正数", "str[]": "字符串列表"}.get(kind, kind)
        labels = ["必填" if key in required else "可选", kind]
        if field.get("minLength"):
            labels.append(f"至少 {field['minLength']} 个字符")
        if field.get("default") is not None:
            labels.append(f"默认 {field['default']}")
        note = _PARAMETER_NOTES.get(key, "")
        if name == SEARCH and key == "top_k":
            note = "初始检索候选数上限，扩展和筛选后条数可变"
        lines.append(f"• **{key}**（{'，'.join(labels)}）{note}")
    return "\n".join(lines)


def supported_identifiers(answer, session, turn, registry, meta):
    """Validate explicit API identifiers, without interpreting claims in natural language."""
    if "identity" in turn.capability_topics or "profiles" in turn.capability_topics:
        profiles = CONFIG["profiles"] if "profiles" in turn.capability_topics else [turn.profile]
        models = {CONFIG["profiles"][p].get("model") for p in profiles}
        if not set(re.findall(r"\bdeepseek-[a-z0-9-]+", answer.lower(), re.ASCII)) <= models:
            return False
    identifiers = set(_IDENTIFIER.findall(answer))
    if identifiers:
        _, tools = scoped_tool_contracts(registry, session, meta, turn)
        fields = tools[turn.help_tool].keys() if turn.help_tool else set().union(*tools.values())
        if not identifiers <= set(tools).union(fields):
            return False
        if "usage" in turn.local_fact_topics and identifiers.intersection(tools):
            position = catalog_position(turn.message, session.memory)
            if position and session.memory.referents.last_catalog[position-1] not in identifiers:
                return False
    return True


def verification_view(answer, turn, memory, registry):
    """Bind field=value to this tool's declared default, never to an unrelated number in prose."""
    if turn.help_tool:
        schema = parameter_model(registry.tools[turn.help_tool]).model_json_schema()
        for key, field in schema["properties"].items():
            value = field.get("default")
            if type(value) in (int, float):
                binding = (rf"\b{re.escape(key)}\b[`*]*\s*(?:=|默认(?:值)?[为是：:]?)"
                           rf"\s*[`*]*{re.escape(str(value))}(?![\w]|[.,]\d|[`*]*\s*[万亿%％])[`*]*")
                answer = re.sub(binding, lambda m: m[0] if _UNIT.match(m.string, m.end()) else key,
                                answer, flags=re.ASCII)
    if "tools" in turn.local_fact_topics:
        count = len(memory.referents.last_catalog)
        return re.sub(rf"(?<![\w.+-]){count}\s*个工具", "这些工具", answer, flags=re.ASCII)
    if "usage" in turn.local_fact_topics and (position := catalog_position(turn.message, memory)):
        return re.sub(rf"第\s*{position}\s*个工具", "该工具", answer)
    return answer


def supplement(answer, facts, turn, memory):
    if "tools" in turn.local_fact_topics:
        catalog = memory.referents.last_catalog
        # A complete model list defines its own display order for the next turn.
        ordered = list(dict.fromkeys(name for name in _IDENTIFIER.findall(answer) if name in catalog))
        if ordered and set(ordered) == set(catalog):
            memory.referents.last_catalog = ordered
            # The catalog is always the last block. Keep independent facts such as identity.
            facts = facts.rpartition("\n\n")[0]
            turn.local_fact_topics.remove("tools")
    return answer if facts in answer else answer + "\n\n" + facts


def capability_facts(session, turn, registry, meta, help_tool=None):
    """Return only facts backed by the profile or by this project's visible contracts."""
    _, tools = scoped_tool_contracts(registry, session, meta, turn)
    facts = {}
    topics = turn.capability_topics
    if "clock" in topics:
        facts["clock"] = f"当前北京时间为 {datetime.now(ZoneInfo('Asia/Shanghai')):%Y-%m-%d %H:%M:%S}。"
    if "identity" in topics:
        facts["identity"] = identity_reply(turn.profile)
    if "profiles" in topics:
        facts["profiles"] = RuntimeCapabilities(turn.profile).describe()
    if "overview" in topics:
        skills = [label for name, label in _OVERVIEW.items() if name in tools]
        facts["overview"] = "可以讨论养护方法、整理技术说明。当前项目支持" + "、".join(skills) + "。"
    if "usage" in topics or "parameters" in topics:
        refs = session.memory.referents
        position = catalog_position(turn.message, session.memory)
        named = list(dict.fromkeys(k for k in _IDENTIFIER.findall(turn.message.lower()) if k in registry.tools))
        name = named[0] if len(named) == 1 else help_tool
        if position is not None:
            if not 1 <= position <= len(refs.last_catalog):
                return None
            name = refs.last_catalog[position-1]
        elif not named and "parameters" in topics:
            name = name or refs.last_help_tool
        if len(named) > 1 and position is None:
            if not set(named) <= tools.keys():
                return None
            if "usage" in topics:
                facts["usage"] = "\n".join(f"{k}　{TOOL_GUIDANCE[k]}" for k in named)
            if "parameters" in topics:
                facts["parameters"] = "\n\n".join(parameter_help(k, registry) for k in named)
        elif name or "parameters" in topics:
            if name not in tools:
                return None
            turn.help_tool = name
            if "usage" in topics:
                prefix = f"上次清单的第 {position} 项是 " if position else ""
                facts["usage"] = f"{prefix}{name}。{TOOL_GUIDANCE.get(name, '')}"
            facts["parameters"] = parameter_help(name, registry)
        elif "tools" not in topics:
            facts["usage"] = "直接说明目标和分析范围即可。" + (
                "需要试排时请给出预算、工法限制等条件。" if SOLVE in tools else "例如，可以询问某种工法的规范依据。")
    if "tools" in topics:
        names = list(tools)
        facts["tools"] = f"当前项目的工具清单（共 {len(names)} 项）\n" + "\n".join(
            f"{i}. {name}　{TOOL_GUIDANCE.get(name, '')}" for i, name in enumerate(names, 1))
        session.memory.referents.last_catalog = names
    if set(tools) == {SEARCH} and (key := next((k for k in ("tools", "overview", "usage") if k in facts), None)):
        facts[key] += "\n当前没有项目数据。要分析具体路段，请先导入检测资料或选择已有项目。"
    turn.local_fact_topics = list(facts)
    return "\n\n".join(facts.values())
