"""Read-only capabilities. Each operation has one owner and a minimum subject scope."""

# key -> (owner, user-facing name, needs a single bound lane unit)
SPECIALS = {
    "inventory_check": ("A1", "对账网格与数据覆盖", False),
    "trace_source": ("A1", "追溯单元与原始测值", True),
    "group_gaps": ("A1", "按来源归并补件", False),
    "lookup_rule": ("A1", "核对工法规则版本", False),
    "find_cases": ("A1", "找同段历史案例与反例", True),
    "assess_need": ("A2", "分析单元的养护需求", True),
    "compare_methods": ("A2", "核对工法条件矩阵", True),
    "check_counterevidence": ("A2", "辨析病因与反证", True),
    "check_cost": ("A3", "复核检测面积与参考费用", True),
    "compare_options": ("A3", "比较互斥方案与效益缺口", True),
    "rank_group": ("A3", "核查投资优先排序条件", False),
    "check_register": ("A4", "查看项目库与模拟变更", False),
    "compare_schedule": ("A4", "核对年度安排与待办", False),
    "assemble_draft": ("A4", "编制年度养护讨论稿", False),
}
