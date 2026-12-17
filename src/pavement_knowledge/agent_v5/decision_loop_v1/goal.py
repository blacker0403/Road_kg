"""A temporary analysis mandate. It is independent of the annual construction-plan ledger."""
from typing import Literal

from pydantic import Field, model_validator

from ..schemas import Contract, DecayModel, Strategy


class Goal(Contract):
    library_years: Literal[1, 5] = 5
    route_id: str | None = Field(None, min_length=1)
    metric: Literal["PQI","MQI"]
    strategy: Strategy
    investment_yuan: float | None = Field(None, gt=0, strict=True)
    decay_model: DecayModel | None = None
    priority: Literal["network","expressway"] = "network"
    hold_spending: bool = Field(False, strict=True)

    @model_validator(mode="after")
    def compatible_priority(self):
        if self.priority == "expressway" and self.strategy != "quality":
            raise ValueError("高速公路优先需要以达标为主要目标。")
        return self

    def describe(self):
        from ..library_allocation import STRATEGIES
        from ..portfolio_v2.decay import NAMES
        parts = [self.route_id or "全项目", "年度" if self.library_years == 1 else "五年",
                 self.metric, STRATEGIES[self.strategy], NAMES.get(self.decay_model,"自动选模")]
        if self.priority == "expressway":
            parts.append("高速公路优先")
        if self.hold_spending:
            parts.append("不超过原试排支出")
        parts.append(f"试算总额 {self.investment_yuan/10000:g} 万元" if self.investment_yuan else "沿用项目预算")
        return "自主决策 · " + " · ".join(parts)
