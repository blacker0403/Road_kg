---
skill_id: artifact_review_and_cell_trace
name: 成果复查与原格核验
description: 回看已有成果，核对声称完成的范围，并按事实标识或成果行追溯原始单元格。
---
# 成果复查与原格核验

1. 按用户所指轮次、范围和成果类型确定 artifact_id，核对版本、状态和行数。旧范围仅能解释当时的结果。
2. 调用 inspect_artifact，沿用原成果 ID 和分页参数。对照请求的段数、年份与有效值，指出缺项。仅查阅时不重算。
3. 调用 trace_source_cells 时，选择 fact_id、row_key 或 artifact_id 配合 row_indices 三种定位方式之一。单次最多 50 条。说明原件、工作表、物理行列、摘要及核验状态。
