"""Process only visible cards. R2 fixes collection, R3 uses the unmodified client controller."""

import re
from copy import deepcopy

from pavement_knowledge.agent_client.conversation import Turn
from pavement_knowledge.agent_client.model import Choice, Operation, Pause
from pavement_knowledge.agent_client.orchestration import (
    MAX_CALLS,
    Delivery,
    RequestTools,
    local_operations,
    parse_proposal,
)
from pavement_knowledge.agent_client.specialists import SPECIALS
from pavement_knowledge.agent_client.task_state import digest

from .gateway import payload_for, validate_card, wire_hash


def fixed(card):
    """A single rule-based batch. Neither case identifiers nor reference answers enter the router."""
    question = card["task"]
    turn = Turn(plan="fixed", question=question, ref="selected" if card["selection"] else "")
    metric = re.search(
        r"(PCI|SRI|RDI|RQI|PBI|PQI)\s*(?:低于|小于|<)\s*(\d+(?:\.\d+)?)", question, re.IGNORECASE
    )
    if re.search("统计|分组|交集|方向表", question):
        filters = [
            k
            for k, r in {
                "repair": "维修复查",
                "safety": "安全线索",
                "decline": "衰减",
                "projects": "预防候选",
                "rehab": "修复复核",
                "pci_only": "仅PCI",
            }.items()
            if r in question
        ]
        group = next(
            (k for k, v in [("direction", "方向"), ("lane", "车道"), ("network", "整体")] if v in question),
            "route",
        )
        op = {
            "tool": "query",
            "group": group,
            "filters": filters,
            "sort": "ratio" if "按占比" in question else "count",
        }
        if metric:
            name = metric[1].lower()
            op.update(metric="pci_standard" if name == "pci" else name, lt=float(metric[2]))
            if re.search("已测|实测|排除缺测", question):
                op.update(denominator="measured_units")
        return [Operation(**op)]
    return local_operations(turn)[:4]


def project(card, arm):
    data = deepcopy(card)
    if arm == "memory":
        data.update(memory=[], recent=[], original_task="", unresolved=[])
    if arm == "skill":
        data.update(methods={})
    if arm == "context":
        data["observations"] = {
            k: {field: v[field] for field in ("tool", "flags")} for k, v in card["observations"].items()
        }
    if arm == "challenge":
        # Remove proactive invitations, not the evidence check or access to a requested investigation.
        data["tools"]["check_counterevidence"] = "补充病因核查"
        if "A2" in data["methods"]:
            data["methods"]["A2"] = "分开历史和现时风险。缺现场回执待补。"
    return data


class Strategy:
    def __init__(self, arm, namespace, ledger=None):
        self.arm, self.namespace, self.ledger = arm, namespace, ledger
        self.begin(1)

    def begin(self, turn):
        self.turn, self.proposals = turn, []

    def status(self):
        return {"ready": self.arm != "R0", "used": len(self.proposals), "limit": MAX_CALLS}

    async def choose(self, source):
        if self.arm == "R0" or len(self.proposals) >= MAX_CALLS:
            raise Pause("该策略不能申请更多模型调用。")
        card = project(source, self.arm)
        slot = f"{self.namespace}/{self.turn}/{len(self.proposals) + 1}"
        if self.ledger is None:
            validate_card(card)
        payload = payload_for(card, self.arm == "challenge")
        row = {
            "slot": slot,
            "wire": wire_hash(payload),
            "visible": digest(source),
            "observation_count": len(card["observations"]),
            "projection_changed": card != source or self.arm == "challenge",
        }
        self.proposals.append(row)
        if self.ledger is None:
            raw = scripted(card)
        else:
            raw = await self.ledger.call(slot, card, challenge=self.arm == "challenge")
        row["raw"] = raw.model_dump()
        result = raw
        if self.arm == "R2":
            # Same model call budget, visible tool set and prompt. Never let it add a collection step.
            requests = fixed(card)
            if not any("applied" in p for p in self.proposals) and requests:
                result = RequestTools(kind="tool", operations=requests)
            elif not isinstance(parse_proposal(raw), Delivery):
                result = Delivery(kind="deliver", gaps=["固定检索批次已结束，请人工核实未完成事项。"])
        row["applied"] = result.model_dump()
        return result


def scripted(card):
    """Development-only stub. It has no access to gold labels."""
    if not card["observations"]:
        ops = fixed(card)
        if "tools" not in card:
            ops = [op for op in ops if op.tool not in SPECIALS]
        if ops:
            return Choice(actions=ops)
    aliases = "".join(f"[{key}]" for key in card["observations"])
    return Choice(answer="请核实本次资料的适用范围，保留待办。" + aliases)
