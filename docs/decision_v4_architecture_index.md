# Decision v4 · D5 技术索引

| 边界 | 值 |
|---|---|
| 入口 | [run_decision_v4.py](../scripts/decision_v4/run_decision_v4.py) |
| 配置 | [决策参数](../configs/decision_v4/decision_v4.yaml) · [工法与费用](../configs/decision_v4/treatment_lcca_v4.yaml) |
| 快照 | [manifest.json](../results/research/decision_v4/manifest.json) · [技术表](../results/research/decision_v4/decision_v4_report.md) |
| [D4 链式锁](../configs/thesis_evaluation_v3/mainline_decision_v4_sha256.json) | `registered_mainline_release=true` · [主线核验记录](progress.md#decision-v4) |
| 元数据 | `decision_analysis` · `advisory_only` · `is_reference_cost_only` · `not_administrative_approval` · `not_causal_lift` |
| 规范状态 | JTG 5210-2018 表 4.0.2 注 1 · `normative_review_status=pending_review` |

## 输入与计算

| 模块 | 输入 | 输出或约束 |
|---|---|---|
| [upstream_v4_adapter](../src/pavement_knowledge/decision_v4/upstream_v4_adapter.py) | K4.2、P3.3、H1/H2/H3、只读 DuckDB | 14,090 个沥青单元、388 个严格候选、独立水泥队列 |
| [copula_smaa_v4](../src/pavement_knowledge/decision_v4/copula_smaa_v4.py) | 全局高斯相关矩阵、三组权重 | 10,000 次抽样，seed=42，v3 共单调对照 |
| [lcca_v4](../src/pavement_knowledge/decision_v4/lcca_v4.py) | 五条自然路径、两条留存曲线 | 8 年 LCCA，管养 PVC、使用者费用和碳排放分列 |
| [dynamic_sectional_milp](../src/pavement_knowledge/decision_v4/dynamic_sectional_milp.py) | D1 选项、车道拓扑、安全承诺 | 单元至多一次、连续施工区间、年度预算、等支出、ε 约束、KPI |
| [robust_and_voi](../src/pavement_knowledge/decision_v4/robust_and_voi.py) | 48 个联合情景、K4.2 补测包、二元信号先验 | Minimax、CVaR 90%、EVPI、EVSI、D-S 排序 |
| [D1 摘要](../results/research/decision_v4/d1/provenance.json) | 追加 `d2` 前的原始 YAML 字节 | D2 配置固定 D1 清单 SHA-256，匹配时直接复用 |
| [D2 摘要](../results/research/decision_v4/d2/provenance.json) | 当前完整 YAML、D1 摘要、代码和输入 | [逐次上下界](../results/research/decision_v4/d2/solver_runs.csv) · [施工段](../results/research/decision_v4/d2/selected_sections_d2.parquet) |
| 根清单 | 仓库相对路径的源码、配置和输入 | `outputs_sha256` 相对快照目录，含 D1/D2 清单及结果 |

## 复核台账与图件

| [ledgers_v4](../src/pavement_knowledge/decision_v4/ledgers_v4.py) | 粒度与依据 |
|---|---|
| [01 设计区间](../results/research/decision_v4/ledgers/01_design_section_schedule_v4.csv) | 2026 年 500 万元、2026–2030 年 2,000 万元，允许过渡连接 |
| [02 安全优先](../results/research/decision_v4/ledgers/02_safety_preemption_ledger_v4.csv) | 两方案分别列示，JTG/T 5310-2026 §6.3.1 |
| [03 桥隧专项](../results/research/decision_v4/ledgers/03_bridge_tunnel_special_ledger_v4.csv) | 单元去重，JTG 5142-2019 §12.1.4–5、§9.1.5、§9.2.1 |
| [04 水泥核查](../results/research/decision_v4/ledgers/04_cement_audit_queue_v4.csv) | 广云 80 个源记录，88 个映射单元，沥青模型交集为零 |
| [05 补测价值](../results/research/decision_v4/ledgers/05_decision_theoretic_voi_workorder_v4.csv) | 5 年参考预算，净值 = EVSI − 全覆盖补测成本 |
| [06 质量检查](../results/research/decision_v4/ledgers/06_acceptance_quality_checklist_v4.csv) | JTG 5220-2020 四表原行、表头、源摘要、适用区间 ID，5.4.2 仅备查 |
| [figures_v4](../src/pavement_knowledge/decision_v4/figures_v4.py) | [四组图](../results/research/decision_v4/figures/) · [600 DPI、文本框与矢量验证](../results/research/decision_v4/figure_validation.json) |

## V6 只读接口

| 接口 | 契约 |
|---|---|
| [DomainAdapter](../src/pavement_knowledge/agent_v6/domain_adapter.py) | 默认 `decision_version="v3"`、`forecast_version="v3_1"`，显式 `decision_version="v4"` |
| [selector_v4](../src/pavement_knowledge/decision_v4/selector_v4.py) | `load_snapshot(horizon_years, budget_yuan)`、`policy_summary(...)`，读取已校验字节 |
| 适用域 | 原始内置路网、2025 起报、全网 PQI、修正 S、1 年或 5 年、D2 精确预算档 |
| 年度档（万元） | 50、100、150、200、250、500，默认 500 |
| 五年档（万元） | 500、1,000、2,000、3,000、5,000，默认 2,000 |
| 指标 | 全网里程加权，两项 KPI 全年均通过才返回 pass，年度档重用 D2 评价函数，五年档读取 D2 表 |
| 风险参照 | 两个期限均标明 5 年 2,000 万元风险参照，绩效方案与最小最大后悔策略分列 |
| [schemas](../src/pavement_knowledge/agent_v6/schemas.py) · [transport](../src/pavement_knowledge/agent_v6/transport.py) | DecisionV4Metrics、DecisionV4Option、options 的 field_offset 分页，外发剔除原始值、定位和自由文本 |
| 前缀 SHA-256 | `18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2` |
| 回归 | [D3 与 V6 测试](../tests/decision_v4/test_d4_pipeline_and_v6_opt_in.py) · [审查修复](../tests/decision_v4/test_d4_review_fixes.py) · [D5 发布](../tests/decision_v4/test_d4_release.py) |
