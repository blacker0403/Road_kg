# 合并与交付检查

- [ ] 同一项目、同一数据和参数版本、同一知识版本及委托范围。路线、方向、车道、桩号与检测年份保持原粒度。
- [ ] 只读角色不能再委托、改记忆、审批、提交或取消作业。最多同时 3 路，每轮派出至多 6 个子任务，含审校。
- [ ] 逐路核对 `completed_with_evidence`、`checked_no_match` 或 `failed_or_timed_out`。并行首胜只采纳已登记的有效赢家。未完成项列入缺口。
- [ ] `observed` 按原知识类型解读，`pending_hitl` 待人工确认，`non_causal` 仅描述观察差异，`model_prediction` 保留预测身份。保留 `partial` 和 `l1_only`，交代 L2 项目核验与 L3 施工设计所需补测。
- [ ] 引用 `subagent_report` 或 `review_report` 时同时保留实际来源。工程数值和条款须由对应工程成果及规范锚点支持。
- [ ] 审校需查验引用成果。每条阻断意见应有真实 `evidence_ref` 和可检查的 `fix_condition`。不得绕过人工否决或改写宿主权威记录。
