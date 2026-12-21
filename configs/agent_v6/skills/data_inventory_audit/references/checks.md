# 统计口径核对

- 单年可用量与同址相邻年配对数分列。多张表的物理行数、去重后检测事实数、不同路段数不能互换。
- 同名路线要继续核对管理段、方向、车道和起讫桩号。不要用方向级指标填补车道事实。
- 逐类报告 observed_zero、missing_not_tested、not_provided、conflict、non_asphalt_excluded。缺失的养护记录保留未知。
- 示例查询 `{"scope":{"year":2024,"metric":"PCI"},"min_value":0,"max_value":0}` 只用于核对 2024 年 PCI 实测零值。
