"""Read reviewed, data-only skill cards from the sealed configuration directory."""
from functools import cache
from typing import Literal

from pydantic import Field, model_validator
import yaml

from ..config_v5 import ROOT
from ..schemas import Contract
from . import CAPABILITIES


class Skill(Contract):
    skill_id: str = Field(pattern=r"^[a-z_]+$")
    name: str
    stage: str
    version: Literal["5.3"]
    trigger_summary: str
    required_tools: list[str] = Field(min_length=1)
    decision_heuristics: list[str] = Field(min_length=1)
    mandatory_disclosures: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def registered(self):
        if set(self.required_tools) - CAPABILITIES.keys():
            raise ValueError("技能引用了未登记的工具。")
        return self


@cache
def catalogue():
    cards = {}
    for path in sorted((ROOT / "configs/agent_v5/skills").glob("skill_*.yaml")):
        card = Skill.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if path.stem != "skill_" + card.skill_id or card.skill_id in cards:
            raise ValueError("技能编号与配置文件不符。")
        cards[card.skill_id] = card
    return cards


def load_skill(skill_id):
    if skill_id not in catalogue():
        raise ValueError("未知的规划技能。")
    return catalogue()[skill_id].model_copy(deep=True)
