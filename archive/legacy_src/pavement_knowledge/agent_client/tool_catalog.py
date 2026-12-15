"""Versioned local read capabilities and verified, on-demand operating guidance."""

import re
from dataclasses import dataclass
from hashlib import sha256

import yaml

from .model import Operation, Pause
from .specialists import SPECIALS
from .workspace import TOOLS

# Only these locally authored summaries may enter an approved provider request.
GUIDES = {
    "A1": (
        "pavement-evidence-review",
        "439cbb6f77ca3b94268c0b1af89440627821ae9b5c0c6c48e9a25c6e0bcff59c",
        "核实来源、时间和覆盖。隔离不推断，缺项不跨单元填补。",
    ),
    "A2": (
        "pavement-diagnosis",
        "1ab211af6f6c6525aebe70d79ca18da7e4e563cecc4dca474c2e70869021e530",
        "分开历史和现时风险。寻找可改变病因判断的反证，缺现场回执待补。",
    ),
    "A3": (
        "pavement-investment-review",
        "ab02a49d1fb26f926cbeeb984ea46fa117a219e791f9b8a1d3d3f15302d07bc4",
        "工法互斥。费用与效果分别核对，无干预对照时不得声称收益。",
    ),
    "A4": (
        "pavement-annual-review",
        "6bd7e07ac84e56f170360d81948b98101281ced78d2592945c1c04a724690197",
        "先核上年执行、资源及前置条件。暂缓项另核加强日常，草案不能派工。",
    ),
}


@dataclass(frozen=True)
class Tool:
    name: str
    label: str
    role: str
    resource: str = "snapshot"
    parallel: bool = True
    needs_unit: bool = False
    version: str = "3.0"
    seconds: int = 12
    access: str = "local_read"
    output: str = "report"

    def validate(self, op, turn, previous):
        if not isinstance(op, Operation) or op.tool != self.name:
            raise Pause("未登记或不匹配的工具。")
        if (
            op.tool == "trial"
            and not turn.action
            and not (
                re.search(r"假设|试排|试算|示例|模拟|情景", turn.question) or turn.recent[-1:] == ["trial"]
            )
        ):
            raise Pause("请明确是否仅用假设样例试排。")
        if op.lt is not None:
            metric = op.metric.removesuffix("_standard")
            values = re.findall(
                rf"(?<![a-z]){metric}(?:_standard)?\s*(?:严格)?(?:小于|低于|不到|<)\s*(\d+(?:\.\d+)?)",
                turn.question,
                flags=re.IGNORECASE,
            )
            if op.lt not in [float(v) for v in values]:
                raise Pause("请明确指标、筛选阈值和方向，不能代填。")
        if op.denominator == "measured_units" and not re.search(
            r"实测|已测|剔除缺测|排除缺测", turn.question
        ):
            raise Pause("没有指定以实测单元为分母，请先确认统计口径。")
        if (
            op.measure != "units"
            and {"lane_km": "车道公里", "direction_km": "方向公里"}[op.measure] not in turn.question
        ):
            raise Pause("长度和单元数口径不同，请先明确长度单位。")
        ref = turn.ref
        if op.index:
            lists = [
                t
                for t in previous
                if t["tool"] in ("safety", "repair", "decline", "projects", "blocked", "samples")
            ]
            if len(lists) != 1 or op.index > len(lists[0]["rows"]):
                raise Pause("需先取得唯一清单回执，再按其中的序号定位。")
            ref = lists[0]["rows"][op.index - 1]["ref"]
            if turn.ref and ref != turn.ref:
                raise Pause("模型选项和已选单元不同，请重新选择。")
        if self.needs_unit and not ref and (not turn.action or op.tool in SPECIALS):
            raise Pause("先在核查清单选择具体单元。")
        return ref

    def read(self, ws, op, turn):
        if self.name == "query":
            return ws.query(op, turn.route)
        return ws.run(op.tool, turn.route, turn.ref, turn.limit, turn.budget)


class Catalog:
    def __init__(self, root):
        roles = {
            "A1": ["standards", "overview", "blocked", "detail", "query"],
            "A2": ["safety", "repair", "decline", "methods"],
            "A3": ["projects", "trial"],
            "A4": ["daily", "annual", "rolling", "materials"],
        }
        self.tools = {}
        for role, names in roles.items():
            for name in names:
                if name in self.tools:
                    raise ValueError("duplicate capability")
                self.tools[name] = Tool(
                    name,
                    TOOLS[name],
                    role,
                    resource="pool" if name == "trial" else "snapshot",
                    parallel=name not in ("trial", "detail", "methods"),
                    needs_unit=name in ("detail", "methods"),
                )
        for key, (role, label, unit) in SPECIALS.items():
            self.tools[key] = Tool(
                key, label, role, needs_unit=unit, resource="verified_read", version="5.0", seconds=30
            )
        if set(self.tools) != set(TOOLS):
            raise ValueError("incomplete client tool catalog")
        self.docs = {}
        for role, (name, expected, _) in GUIDES.items():
            path = root / "docs/agent_harness/skills" / name / "SKILL.md"
            try:
                with path.open() as stream:
                    if stream.readline().strip() != "---":
                        continue
                    lines = []
                    for line in stream:
                        if line.strip() == "---":
                            break
                        lines.append(line)
                info = yaml.safe_load("".join(lines))
                if info["name"] == name:
                    self.docs[role] = {
                        "path": path,
                        "name": name,
                        "description": info["description"],
                        "version": info["metadata"]["version"],
                        "sha": expected,
                    }
            except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
                continue

    def guidance(self, role):
        doc = self.docs.get(role)
        if not doc:
            return None
        try:
            if sha256(doc["path"].read_bytes()).hexdigest() != doc["sha"]:
                return None
        except OSError:
            return None
        return {**{k: v for k, v in doc.items() if k != "path"}, "instruction": GUIDES[role][2]}
