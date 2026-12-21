# 原格回读核对

- 筛选、排序或翻页后，用 inspect_artifact 返回的 artifact_row_index 填写 row_indices。原表首行的索引为 0。分组和多指标核验按展开后的原格计数，每次最多 50 条。
- 宽行按 pagination.next_args 续读。field_slice.offset 是行内起点，items 是本页明细，total 是该字段的明细总数。
- 从预测追溯到的是输入观测。原格能支持基期值和来源，无法直接验证未来值。
- 分开报告原格回读是否成功、摘要是否一致、原始值及清洗口径。缺失文件或定位冲突需保留未核实状态。
