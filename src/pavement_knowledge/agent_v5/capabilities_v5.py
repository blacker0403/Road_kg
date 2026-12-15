"""Trusted runtime facts for capability questions, independent of engineering execution."""
import re

from ..agent_v4.planner import (FACTS, LCCA, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI, is_identity_question)
from .config_v5 import CONFIG, RuntimeCapabilities
from .llm_client_v5 import TOOL_GUIDANCE, identity_reply, scoped_tool_contracts

_OVERVIEW = {SEARCH: "检索规范和工法依据", FACTS: "核对检测与养护记录", SCREEN: "筛查工法适用性",
             VOI: "安排补测", PREDICT: "预测路况", SMAA: "比较养护优先级", LCCA: "估算全寿命周期费用",
             SOLVE: "按预算试排并比较方案"}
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


def requested_topics(message, memory, mode, proposed=()):
    """Use structured topics first. Keep offline and older untagged replies usable."""
    topics = list(proposed)
    text = message.lower().replace("tools", "工具").replace("tool", "工具")
    if any(is_identity_question(part) for part in re.split(r"[，,。？?!！]", text)):
        topics.append("identity")
    if mode == "capabilities" and ("工具" not in text or "模式" in text):
        topics.append("profiles")
    if any(word in text for word in ("有什么功能", "哪些功能", "哪些能力", "能做什么", "能干什么")):
        topics.append("overview")
    if catalog_position(text, memory) is not None:
        topics = [t for t in topics if t != "tools"]
        topics.append("usage")
    elif "工具" in text or any(name in text for name in TOOL_GUIDANCE):
        before, _, after = text.rpartition("工具")
        if (any(word in before for word in ("哪些", "列出", "有什么", "多少"))
                or after.strip().startswith(("清单", "有哪些", "有什么", "有多少"))):
            topics.append("tools")
        elif any(word in text for word in ("怎么用", "怎么使用", "如何使用")):
            topics.append("usage")
    return list(dict.fromkeys(topics))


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
        if not identifiers <= set(tools).union(*tools.values()):
            return False
        if "usage" in turn.local_fact_topics and identifiers.intersection(tools):
            position = catalog_position(turn.message, session.memory)
            if position and session.memory.referents.last_catalog[position-1] not in identifiers:
                return False
    return True


def verification_view(answer, turn, memory):
    """Bind only the exact catalog count or the requested position, never engineering quantities."""
    if "tools" in turn.local_fact_topics:
        count = len(memory.referents.last_catalog)
        return re.sub(rf"(?<![\w.+-]){count}\s*个工具", "这些工具", answer, flags=re.ASCII)
    if "usage" in turn.local_fact_topics and (position := catalog_position(turn.message, memory)):
        return re.sub(rf"第\s*{position}\s*个工具", "该工具", answer)
    return answer


def supplement(answer, facts, turn, memory):
    if turn.capability_topics == ["tools"]:
        catalog = memory.referents.last_catalog
        # A complete model list defines its own display order for the next turn.
        ordered = [name for name in _IDENTIFIER.findall(answer) if name in catalog]
        if len(ordered) == len(catalog) and set(ordered) == set(catalog):
            memory.referents.last_catalog = ordered
            turn.local_fact_topics = []
            return answer
    return answer if facts in answer else answer + "\n\n" + facts


def capability_facts(session, turn, registry, meta):
    """Return only facts backed by the profile or by this project's visible contracts."""
    _, tools = scoped_tool_contracts(registry, session, meta, turn)
    facts = {}
    topics = turn.capability_topics
    if "identity" in topics:
        facts["identity"] = identity_reply(turn.profile)
    if "profiles" in topics:
        facts["profiles"] = RuntimeCapabilities(turn.profile).describe()
    if "overview" in topics:
        skills = [label for name, label in _OVERVIEW.items() if name in tools]
        facts["overview"] = "可以讨论养护方法、整理技术说明。当前项目支持" + "、".join(skills) + "。"
    if "usage" in topics:
        position = catalog_position(turn.message, session.memory)
        named = [k for k in _IDENTIFIER.findall(turn.message.lower()) if k in registry.tools]
        if position is not None:
            previous = session.memory.referents.last_catalog
            if not 1 <= position <= len(previous) or previous[position-1] not in tools:
                return None
            name = previous[position-1]
            facts["usage"] = f"上次清单的第 {position} 项是 {name}。{TOOL_GUIDANCE.get(name, '')}"
        elif named:
            if not set(named) <= tools.keys():
                return None
            facts["usage"] = "\n".join(f"{name}　{TOOL_GUIDANCE.get(name, '')}" for name in named)
        else:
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
