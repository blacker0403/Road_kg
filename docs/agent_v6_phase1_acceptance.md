# 8788 工作台 Phase 1 验收记录

2026-12-28 · 仅覆盖用户体验测评 P0-01、P0-02、P0-03。原始问题见本地 `results/research/engineer_ux_eval_20261228/第一人称用户体验测评报告.md` 第 812–832 行。以下为离线试编结果，不构成工程签发或工程量结算。

## 修复与使用边界

- **P0-01　技术等级与工程前提**　原路径将缺少技术等级列当作整批建库或排程的阻断条件。单表、多表、批量预检及项目参数、表格页现可按路线和起讫桩号核定。G/S 编号或高速名称提示仅产生 `route_inferred_l1`，保留“公路技术等级待L2核认”和 `l2_verified=false`。原表实测、无效值与冲突有独立来源。工程师确认后用 `engineer_confirmed`。工程前提按项目版本、空间范围、有效期与预算年限区分，重复登记复用记录，同条件变更确认后取代旧值，保留回滚历史。
- **P0-02　规划年度与资金**　规划请求中的年度曾落入五年默认值，项目单年预算和总包曾被当成逐年金额。按检测基年区分目标年度，分别传递总额和年度向量。零元为硬上限，未设分年限额且有总包时显示“受总包约束”。预览、已存版本、回放和导出共用实际逐年数值。修订既有年度上限测试的输入，明确提供逐年上限，保留其全部断言，另测旧单年金额不得广播。
- **P0-03　复核、统计与版本**　原主栏只看单一标记，统计又在排除水泥、专项和隔离单元后计算。现按范围全量单元去重，合并 H2、实测抗滑、规划期触发和待补项，先判定专项，再判定规划期抗滑，缺测单列。导入数据仅凭可核对的原始来源关联 H1/H2。工作台新会话显式提交 `v3_4` 和 `v4_1`，健康接口给出相同 UI 默认值，省略两项的旧 API 请求、明确指定的旧引擎及历史会话沿用原契约。附加费默认关闭。
- **保存与复算**　旧项目库入口只接收原有规划格式。新增 v4.1 试编路径，核对项目版本、会话、适用前提、范围、年度和金额。对限时可行解固定所选单元、年份及工法，复验安全优先、连片、施工费用和预算约束，逐行及指标比对通过才保存。禁止以另一轮限时搜索结果替换已预览方案。保留 L1 试编状态，零段、反事实及版本失配不允许作为有效施工安排入库。

## 广东临时项目

按项目库用途建项，未修改原 Excel。2020–2025 年资料按 2025 年起报。七条管理路段对应 6 个路线编码。初次试排只用预填等级，确认核验在隔离副本中进行。每组重复确认多出的卡片数与冲突数均为 0。年度预算从 1,000 万更新至 2,000 万后重排，项目基础输入摘要不变。

| 输入 | 历史记录 | 基年单元 | 预填路线 | 确认等级后单元 | K86+800–K86+900 修改单元 | 确认后年度段数 |
|---|---:|---:|---:|---:|---:|---:|
| 广云 27 份 | 8,952 | 1,492 | 1 | 1,492 | 4 | 134 |
| 七路合表 1 份 | 60,346 | 14,824 | 6 | 14,824 | 4 | 240 |
| 分表 94 份 | 60,346 | 14,824 | 6 | 14,824 | 4 | 240 |

一年期仅含 2026 年，总额和年度上限均为 20,000,000 元。五年期共 50,000,000 元，2026–2030 各年上限均为 10,000,000 元。Sheet 4 的 B12、B13、B14、B15 分别是水泥、特殊构造物、质量隔离、安全复核的单元数。类别可交叉，不能相加作为总单元数。

| 输入 | 实施年 | 拟安排段数 | 拟安排单元 | 试算支出（元） | Sheet 4 B12–B15 |
|---|---|---:|---:|---:|---|
| 广云 27 份 | 2026 | 134 | 496 | 19,979,290 | 80 / 216 / 654 / 68 |
| 广云 27 份 | 2026–2030 | 198 | 612 | 34,589,050 | 80 / 216 / 654 / 374 |
| 七路合表 1 份 | 2026 | 240 | 810 | 19,999,185 | 80 / 5134 / 654 / 165 |
| 七路合表 1 份 | 2026–2030 | 447 | 1,358 | 44,732,435 | 80 / 5134 / 654 / 199 |
| 分表 94 份 | 2026 | 240 | 810 | 19,999,185 | 80 / 5134 / 654 / 165 |
| 分表 94 份 | 2026–2030 | 446 | 1,359 | 44,776,810 | 80 / 5134 / 654 / 199 |

### 五年逐年支出（元）

| 输入 | 2026 | 2027 | 2028 | 2029 | 2030 | 求解相对间隙 |
|---|---:|---:|---:|---:|---:|---:|
| 广云 27 份 | 9,228,400 | 10,000,000 | 9,993,000 | 5,367,650 | 0 | 0.02459% |
| 七路合表 1 份 | 9,998,485 | 9,996,075 | 9,992,985 | 9,978,390 | 4,766,500 | 0.02678% |
| 分表 94 份 | 9,998,610 | 9,952,605 | 9,990,735 | 9,984,360 | 4,850,500 | 0.03788% |

三份五年方案均为 `time_limit_incumbent`，满足所列资金约束，未证实全局最优。合表和分表独立限时求解，段数与金额不同。各自保存回放均与对应预览一致。

### 安全复核

| 输入 | 实施年 | 需安全专项复核 | 规划期抗滑待核 | 缺抗滑指标待核 | 正常 | 核对明细行 |
|---|---|---:|---:|---:|---:|---:|
| 广云 27 份 | 2026 | 53 | 15 | 744 | 680 | 1,492 |
| 广云 27 份 | 2026–2030 | 53 | 321 | 744 | 374 | 1,492 |
| 七路合表 1 份 | 2026 | 156 | 9 | 5,850 | 8,809 | 14,824 |
| 七路合表 1 份 | 2026–2030 | 156 | 43 | 5,850 | 8,775 | 14,824 |
| 分表 94 份 | 2026 | 156 | 9 | 5,850 | 8,809 | 14,824 |
| 分表 94 份 | 2026–2030 | 156 | 43 | 5,850 | 8,775 | 14,824 |

安全复核数取前两类之和。三组 G80 K86+800 上行 A 车道的 SRI 为 74.49，均显示“需安全专项复核”。六份预览合计 62,280 行，逐行核对前端状态和 CSV，去除缓存状态后重新判定也一致，安全列与同一行的需求或缺项冲突为 0。分页预览及保存后回读的全范围指标、逐年上限和两次导出的 Sheet 4 计数一致，已存与预览 CSV 字节相同。

## 回归与基线

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src uv run --frozen --no-sync python -B -m pytest tests/decision_v4_1 tests/agent_v6 -q
```

- 全套回归 `2132 passed, 1 warning in 691.83s (0:11:31)`。外层使用 `PYTEST_ADDOPTS=-v` 抵消仓库附加的一次静默选项，便于保留原始计数行。唯一警告来自云罗工作簿缺少默认样式，openpyxl 采用内置样式，导入断言通过。
- 原版 `tests/agent_v6/test_v6_release.py` 单独运行 `60 passed in 4.02s`。默认特性、19 个工具及默认提示前缀保持原值。恢复旧会话时按完整工具定义匹配预测提示，保留原版本绑定和摘要校验。开工前留存的四份提示与工具快照在六组引擎和技能绑定下均逐字节恢复。
- V5 区域导入、项目管理、项目库与工作流回归 `45 passed in 7.50s`。本地 WebKit 以 1280 和 390 像素视口验证合成 CSV 导入、等级修改、含零年度上限、保存导出及旧会话恢复。广东实表通过本地接口及实际前端渲染模块核对，未调用在线模型。
- 与开工快照对照，原 30 份主线清单、两份提示文件、发布测试文件、锁文件 34/34 一致。子清单仅接续工作区代码，单独标明开工前已存在的 33 个差异，保留父清单和全部 176 项历史产物摘要。主线 888 项零漂移。九份 F0 历史清单另核对 830 项，零漂移。未将工作区内容发布为旧版实验。

## 本阶段文件清单

以本阶段开始前的工作区为基准。批量导入模块已在工作区中存在，按修改列出。下表共 45 项，另有本机同步库的一页交接简报。

| 操作 | 路径 |
|---|---|
| 修改 | [`PROJECT_CONTEXT.md`](../PROJECT_CONTEXT.md) |
| 修改 | [`app/agent_v6/app.js`](../app/agent_v6/app.js) |
| 修改 | [`app/agent_v6/artifact_views.js`](../app/agent_v6/artifact_views.js) |
| 修改 | [`app/agent_v6/batch_import_dialog.js`](../app/agent_v6/batch_import_dialog.js) |
| 修改 | [`app/agent_v6/index.html`](../app/agent_v6/index.html) |
| 修改 | [`app/agent_v6/project_dialogs.js`](../app/agent_v6/project_dialogs.js) |
| 修改 | [`app/agent_v6/styles.css`](../app/agent_v6/styles.css) |
| 新增 | [`configs/agent_v6/releases/workbench_phase1_20261228_sha256.json`](../configs/agent_v6/releases/workbench_phase1_20261228_sha256.json) |
| 新增 | [`docs/agent_v6_phase1_acceptance.md`](../docs/agent_v6_phase1_acceptance.md) |
| 修改 | [`docs/progress.md`](../docs/progress.md) |
| 修改 | [`src/pavement_knowledge/agent_v5/data_onboarding.py`](../src/pavement_knowledge/agent_v5/data_onboarding.py) |
| 新增 | [`src/pavement_knowledge/agent_v5/highway_grades.py`](../src/pavement_knowledge/agent_v5/highway_grades.py) |
| 修改 | [`src/pavement_knowledge/agent_v5/project_parameters.py`](../src/pavement_knowledge/agent_v5/project_parameters.py) |
| 修改 | [`src/pavement_knowledge/agent_v5/schemas.py`](../src/pavement_knowledge/agent_v5/schemas.py) |
| 修改 | [`src/pavement_knowledge/agent_v5/workspace_manager.py`](../src/pavement_knowledge/agent_v5/workspace_manager.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/batch_import.py`](../src/pavement_knowledge/agent_v6/batch_import.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/context_manager.py`](../src/pavement_knowledge/agent_v6/context_manager.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/decision_template.py`](../src/pavement_knowledge/agent_v6/decision_template.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/domain_adapter.py`](../src/pavement_knowledge/agent_v6/domain_adapter.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/feature_flags.py`](../src/pavement_knowledge/agent_v6/feature_flags.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/guardrails.py`](../src/pavement_knowledge/agent_v6/guardrails.py) |
| 新增 | [`src/pavement_knowledge/agent_v6/planning_premises.py`](../src/pavement_knowledge/agent_v6/planning_premises.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/planning_text.py`](../src/pavement_knowledge/agent_v6/planning_text.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/project_memory.py`](../src/pavement_knowledge/agent_v6/project_memory.py) |
| 新增 | [`src/pavement_knowledge/agent_v6/rolling_library.py`](../src/pavement_knowledge/agent_v6/rolling_library.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/server_v6.py`](../src/pavement_knowledge/agent_v6/server_v6.py) |
| 新增 | [`src/pavement_knowledge/agent_v6/source_reviews.py`](../src/pavement_knowledge/agent_v6/source_reviews.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/supplemental_tables.py`](../src/pavement_knowledge/agent_v6/supplemental_tables.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/tools.py`](../src/pavement_knowledge/agent_v6/tools.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/transport.py`](../src/pavement_knowledge/agent_v6/transport.py) |
| 修改 | [`src/pavement_knowledge/agent_v6/unified_project.py`](../src/pavement_knowledge/agent_v6/unified_project.py) |
| 修改 | [`src/pavement_knowledge/core/manifests.py`](../src/pavement_knowledge/core/manifests.py) |
| 新增 | [`src/pavement_knowledge/decision_v4_1/grade_assumptions.py`](../src/pavement_knowledge/decision_v4_1/grade_assumptions.py) |
| 修改 | [`src/pavement_knowledge/decision_v4_1/network_loader.py`](../src/pavement_knowledge/decision_v4_1/network_loader.py) |
| 新增 | [`src/pavement_knowledge/decision_v4_1/review_inventory.py`](../src/pavement_knowledge/decision_v4_1/review_inventory.py) |
| 修改 | [`src/pavement_knowledge/decision_v4_1/rolling_unified_planner.py`](../src/pavement_knowledge/decision_v4_1/rolling_unified_planner.py) |
| 修改 | [`src/pavement_knowledge/decision_v4_1/template_exporter.py`](../src/pavement_knowledge/decision_v4_1/template_exporter.py) |
| 新增 | [`tests/agent_v6/test_phase1_budget.py`](../tests/agent_v6/test_phase1_budget.py) |
| 新增 | [`tests/agent_v6/test_phase1_grade_import.py`](../tests/agent_v6/test_phase1_grade_import.py) |
| 新增 | [`tests/agent_v6/test_phase1_release.py`](../tests/agent_v6/test_phase1_release.py) |
| 新增 | [`tests/agent_v6/test_phase1_ui.py`](../tests/agent_v6/test_phase1_ui.py) |
| 新增 | [`tests/agent_v6/test_phase1_workbench.py`](../tests/agent_v6/test_phase1_workbench.py) |
| 新增 | [`tests/decision_v4_1/test_phase1_inventory.py`](../tests/decision_v4_1/test_phase1_inventory.py) |
| 新增 | [`tests/decision_v4_1/test_phase1_planner.py`](../tests/decision_v4_1/test_phase1_planner.py) |
| 修改 | [`tests/decision_v4_1/test_v4_1_agent_v6_integration.py`](../tests/decision_v4_1/test_v4_1_agent_v6_integration.py) |
