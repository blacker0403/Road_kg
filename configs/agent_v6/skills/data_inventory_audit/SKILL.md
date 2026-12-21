---
skill_id: data_inventory_audit
name: 资料盘点与质量核查
description: 盘点已发布资料、检测覆盖和缺项，核对零值、冲突与排除原因。
---
# 资料盘点与质量核查

1. 调用 inspect_project_inventory，先报所选版本、文件与检测年范围，再按路线、管理段、方向和车道说明覆盖。
2. 对疑点调用 query_measured_records，按原始粒度检查实测行。实测零值参与统计，未检测、未提供、冲突和非沥青排除分别计数。
3. 说明缺项影响哪一层判断。用户只问盘点时到此为止。如需原格，按 fact_id 追溯。另问规划条件时再调用 assess_planning_readiness。
