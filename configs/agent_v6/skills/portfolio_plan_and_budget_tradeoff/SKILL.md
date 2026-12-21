---
skill_id: portfolio_plan_and_budget_tradeoff
name: 养护项目库与预算比较
description: 在明确约束下试排候选养护项目，比较预算、连续施工段与情景差异。
---
# 养护项目库与预算比较

1. 确认规划年限、预算金额与单位、目标及空间范围。区分养护资金和补测经费。用 assess_planning_readiness 查询计价前提。
2. 按用户给定约束调用 generate_maintenance_plan。分别说明需求、可计价候选、连续施工段和未安排原因。仅有 L1 需求时保留排序，列出宽度、单价等缺口。
3. 对已有情景调用 compare_scenarios_and_sensitivity，传入同口径的 artifact_ids。需要新增情景时先按明确的新约束试排。只交付候选结果。
