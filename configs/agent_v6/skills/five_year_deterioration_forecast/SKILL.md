---
skill_id: five_year_deterioration_forecast
name: 五年路况预测
description: 以同址历史观测推演未来路况，核对逐段逐年覆盖并解释缺基期路段。
---
# 五年路况预测

1. 核对指标、空间范围和起报年。需要检查配对时调用 assess_planning_readiness。预测委托必须继续调用 run_performance_forecast，传入 horizon_years 为 5，已指定的起报年放在 scope.as_of_year。
2. 以 forecast 回执的 metrics 和 issues 汇总覆盖段数、总段数、有效预测值数和未算原因。只有用户要看明细时才用 inspect_artifact 分页。缺少起报年观测的段不能拿别处数值补齐。
3. 用户明确扩大到所有路段时传入 scope.all_segments 为 true，保留起报年和指标。旧范围成果仅用于追溯。用户只查阅成果时直接打开已有表。
