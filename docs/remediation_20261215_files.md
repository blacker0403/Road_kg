# 2026-12-15 主线整改逐文件清单

共 328 个文件，其中新增 156 个、修改 172 个、删除 0 个。以本轮开工前的内容快照为准，包含被 Git 忽略的本地产物、整改前备份及本清单自身。先前目录精简造成的其他工作区变更不计入。

代码和配置以[主线清单](../configs/thesis_evaluation_v3/mainline_sha256.json)与[原登记](../archive/pre_remediation_20261215/mainline_sha256.json)对照。当前输出由对应发布目录的 `manifest.json` 登记。旧版报告、图表和预测数据的完整摘要见[快照校验表](../archive/pre_remediation_20261215/SHA256SUMS)。专家盲评目录、Agent V4 冻结交付与受保护输入均无内容变更。整改前快照仅保存在本地，已从 Git 状态中排除。复审后的验证结果见[进度记录](progress.md#remediation-20261215)。

| 类别 | 新增 | 修改 | 合计 |
|---|---:|---:|---:|
| 配置与主线摘要 | 1 | 6 | 7 |
| 源码 | 0 | 42 | 42 |
| 运行与审计脚本 | 0 | 8 | 8 |
| 研究台前端 | 0 | 1 | 1 |
| 测试 | 0 | 13 | 13 |
| 预测数据 | 0 | 7 | 7 |
| 研究发布 | 2 | 92 | 94 |
| 接续与进度 | 1 | 2 | 3 |
| 归档规则与诊断源码原件 | 1 | 1 | 2 |
| 整改前快照 | 151 | 0 | 151 |

主线、文档、归档规则与诊断源码原件合计 177 个文件，另新增快照 151 个文件。路径均相对仓库根目录。

## 配置与主线摘要

| 操作 | 路径 |
|---|---|
| 修改 | [`configs/decision_v3/decision_v3.yaml`](../configs/decision_v3/decision_v3.yaml) |
| 修改 | [`configs/decision_v3/treatment_lcca_catalog.yaml`](../configs/decision_v3/treatment_lcca_catalog.yaml) |
| 修改 | [`configs/knowledge_v4_1/knowledge_v4_1.yaml`](../configs/knowledge_v4_1/knowledge_v4_1.yaml) |
| 修改 | [`configs/prediction_v3_1/pred_v3_1.yaml`](../configs/prediction_v3_1/pred_v3_1.yaml) |
| 修改 | [`configs/thesis_evaluation_v3/blind_protocol.yaml`](../configs/thesis_evaluation_v3/blind_protocol.yaml) |
| 修改 | [`configs/thesis_evaluation_v3/mainline_sha256.json`](../configs/thesis_evaluation_v3/mainline_sha256.json) |
| 新增 | [`configs/thesis_evaluation_v3/protocol.yaml`](../configs/thesis_evaluation_v3/protocol.yaml) |

## 源码

| 操作 | 路径 |
|---|---|
| 修改 | [`src/pavement_knowledge/agent_v4/model_bundle.py`](../src/pavement_knowledge/agent_v4/model_bundle.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/orchestrator.py`](../src/pavement_knowledge/agent_v4/orchestrator.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/plan_ledgers.py`](../src/pavement_knowledge/agent_v4/plan_ledgers.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/tools_decision.py`](../src/pavement_knowledge/agent_v4/tools_decision.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/tools_knowledge.py`](../src/pavement_knowledge/agent_v4/tools_knowledge.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/tools_prediction.py`](../src/pavement_knowledge/agent_v4/tools_prediction.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py`](../src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py) |
| 修改 | [`src/pavement_knowledge/agent_v4/workspace_manager.py`](../src/pavement_knowledge/agent_v4/workspace_manager.py) |
| 修改 | [`src/pavement_knowledge/core/manifests.py`](../src/pavement_knowledge/core/manifests.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/engineering_ledger_exporter.py`](../src/pavement_knowledge/decision_v3/engineering_ledger_exporter.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/experiments.py`](../src/pavement_knowledge/decision_v3/experiments.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/external_network.py`](../src/pavement_knowledge/decision_v3/external_network.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/integrity.py`](../src/pavement_knowledge/decision_v3/integrity.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/lcca_catalog.py`](../src/pavement_knowledge/decision_v3/lcca_catalog.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/network_decision_adapter.py`](../src/pavement_knowledge/decision_v3/network_decision_adapter.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/sectional_milp.py`](../src/pavement_knowledge/decision_v3/sectional_milp.py) |
| 修改 | [`src/pavement_knowledge/decision_v3/tiered_queues.py`](../src/pavement_knowledge/decision_v3/tiered_queues.py) |
| 修改 | [`src/pavement_knowledge/knowledge_v4_1/combinatorial_voi.py`](../src/pavement_knowledge/knowledge_v4_1/combinatorial_voi.py) |
| 修改 | [`src/pavement_knowledge/knowledge_v4_1/deontic_screening.py`](../src/pavement_knowledge/knowledge_v4_1/deontic_screening.py) |
| 修改 | [`src/pavement_knowledge/knowledge_v4_1/network_adapter.py`](../src/pavement_knowledge/knowledge_v4_1/network_adapter.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_1/copula_joint_pqi.py`](../src/pavement_knowledge/prediction_v3_1/copula_joint_pqi.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_1/evaluation_v3_1.py`](../src/pavement_knowledge/prediction_v3_1/evaluation_v3_1.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_1/forecast.py`](../src/pavement_knowledge/prediction_v3_1/forecast.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_1/integrity.py`](../src/pavement_knowledge/prediction_v3_1/integrity.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_1/markov_ipcw_sensitivity.py`](../src/pavement_knowledge/prediction_v3_1/markov_ipcw_sensitivity.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_1/three_state_tail_model.py`](../src/pavement_knowledge/prediction_v3_1/three_state_tail_model.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_2/baselines.py`](../src/pavement_knowledge/prediction_v3_2/baselines.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_2/decay_model.py`](../src/pavement_knowledge/prediction_v3_2/decay_model.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_2/evidence.py`](../src/pavement_knowledge/prediction_v3_2/evidence.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_2/reporting.py`](../src/pavement_knowledge/prediction_v3_2/reporting.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_2/simulator.py`](../src/pavement_knowledge/prediction_v3_2/simulator.py) |
| 修改 | [`src/pavement_knowledge/prediction_v3_2/validation.py`](../src/pavement_knowledge/prediction_v3_2/validation.py) |
| 修改 | [`src/pavement_knowledge/research_v3_ui/audit.py`](../src/pavement_knowledge/research_v3_ui/audit.py) |
| 修改 | [`src/pavement_knowledge/research_v3_ui/repository.py`](../src/pavement_knowledge/research_v3_ui/repository.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/__init__.py`](../src/pavement_knowledge/thesis_evaluation_v3/__init__.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/ablation_stats.py`](../src/pavement_knowledge/thesis_evaluation_v3/ablation_stats.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/decision_stats.py`](../src/pavement_knowledge/thesis_evaluation_v3/decision_stats.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/figures.py`](../src/pavement_knowledge/thesis_evaluation_v3/figures.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/generalizability_e2e.py`](../src/pavement_knowledge/thesis_evaluation_v3/generalizability_e2e.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/integrity.py`](../src/pavement_knowledge/thesis_evaluation_v3/integrity.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/prediction_stats.py`](../src/pavement_knowledge/thesis_evaluation_v3/prediction_stats.py) |
| 修改 | [`src/pavement_knowledge/thesis_evaluation_v3/report.py`](../src/pavement_knowledge/thesis_evaluation_v3/report.py) |

## 运行与审计脚本

| 操作 | 路径 |
|---|---|
| 修改 | [`scripts/agent_v4/evaluation_audit.py`](../scripts/agent_v4/evaluation_audit.py) |
| 修改 | [`scripts/audit_research_v3_ui.py`](../scripts/audit_research_v3_ui.py) |
| 修改 | [`scripts/decision_v3/run_decision_v3_pipeline.py`](../scripts/decision_v3/run_decision_v3_pipeline.py) |
| 修改 | [`scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py`](../scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py) |
| 修改 | [`scripts/prediction_v3_1/run_pred_v3_1_experiments.py`](../scripts/prediction_v3_1/run_pred_v3_1_experiments.py) |
| 修改 | [`scripts/prediction_v3_2/run_pred_v3_2_experiments.py`](../scripts/prediction_v3_2/run_pred_v3_2_experiments.py) |
| 修改 | [`scripts/prediction_v3_2/run_v4_acceptance.py`](../scripts/prediction_v3_2/run_v4_acceptance.py) |
| 修改 | [`scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py`](../scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py) |

## 研究台前端

| 操作 | 路径 |
|---|---|
| 修改 | [`app/research_v2/js/ledger_drawer.js`](../app/research_v2/js/ledger_drawer.js) |

## 测试

| 操作 | 路径 |
|---|---|
| 修改 | [`tests/agent_v4/test_wave1_tools.py`](../tests/agent_v4/test_wave1_tools.py) |
| 修改 | [`tests/agent_v4/test_wave2_orchestrator.py`](../tests/agent_v4/test_wave2_orchestrator.py) |
| 修改 | [`tests/agent_v4/test_wave3_server_ui.py`](../tests/agent_v4/test_wave3_server_ui.py) |
| 修改 | [`tests/agent_v4/test_wave4_evaluation.py`](../tests/agent_v4/test_wave4_evaluation.py) |
| 修改 | [`tests/decision_v3/test_decision_v3.py`](../tests/decision_v3/test_decision_v3.py) |
| 修改 | [`tests/knowledge_v4_1/test_knowledge_v4_1.py`](../tests/knowledge_v4_1/test_knowledge_v4_1.py) |
| 修改 | [`tests/prediction_v3_1/test_prediction_v3_1.py`](../tests/prediction_v3_1/test_prediction_v3_1.py) |
| 修改 | [`tests/prediction_v3_2/test_archive.py`](../tests/prediction_v3_2/test_archive.py) |
| 修改 | [`tests/prediction_v3_2/test_baselines.py`](../tests/prediction_v3_2/test_baselines.py) |
| 修改 | [`tests/prediction_v3_2/test_dynamics.py`](../tests/prediction_v3_2/test_dynamics.py) |
| 修改 | [`tests/prediction_v3_2/test_v4_integration.py`](../tests/prediction_v3_2/test_v4_integration.py) |
| 修改 | [`tests/research_v3_ui/test_research_v3_ui.py`](../tests/research_v3_ui/test_research_v3_ui.py) |
| 修改 | [`tests/thesis_evaluation_v3/test_thesis_evaluation_v3.py`](../tests/thesis_evaluation_v3/test_thesis_evaluation_v3.py) |

## 预测数据

| 操作 | 路径 |
|---|---|
| 修改 | [`data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet`](../data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet) |
| 修改 | [`data/prediction_v3_1/operational_2025_v3_1.parquet`](../data/prediction_v3_1/operational_2025_v3_1.parquet) |
| 修改 | [`data/prediction_v3_2/assumption_envelope.parquet`](../data/prediction_v3_2/assumption_envelope.parquet) |
| 修改 | [`data/prediction_v3_2/forward_predictions.parquet`](../data/prediction_v3_2/forward_predictions.parquet) |
| 修改 | [`data/prediction_v3_2/model.json`](../data/prediction_v3_2/model.json) |
| 修改 | [`data/prediction_v3_2/operational_2025.parquet`](../data/prediction_v3_2/operational_2025.parquet) |
| 修改 | [`data/prediction_v3_2/origin_posterior.parquet`](../data/prediction_v3_2/origin_posterior.parquet) |

## 研究发布

| 操作 | 路径 |
|---|---|
| 修改 | [`results/research/decision_v3/acceptance.json`](../results/research/decision_v3/acceptance.json) |
| 修改 | [`results/research/decision_v3/decision_v3_report.md`](../results/research/decision_v3/decision_v3_report.md) |
| 修改 | [`results/research/decision_v3/epsilon_pareto_grid.csv`](../results/research/decision_v3/epsilon_pareto_grid.csv) |
| 修改 | [`results/research/decision_v3/excluded_options.csv`](../results/research/decision_v3/excluded_options.csv) |
| 修改 | [`results/research/decision_v3/frontier_selected_options.parquet`](../results/research/decision_v3/frontier_selected_options.parquet) |
| 修改 | [`results/research/decision_v3/frozen_v2_replay.csv`](../results/research/decision_v3/frozen_v2_replay.csv) |
| 修改 | [`results/research/decision_v3/generalizability_external_network.json`](../results/research/decision_v3/generalizability_external_network.json) |
| 修改 | [`results/research/decision_v3/ledgers/01_design_section_schedule.csv`](../results/research/decision_v3/ledgers/01_design_section_schedule.csv) |
| 修改 | [`results/research/decision_v3/ledgers/02_safety_preemption_ledger.csv`](../results/research/decision_v3/ledgers/02_safety_preemption_ledger.csv) |
| 修改 | [`results/research/decision_v3/ledgers/04_field_testing_workorder.csv`](../results/research/decision_v3/ledgers/04_field_testing_workorder.csv) |
| 修改 | [`results/research/decision_v3/ledgers/05_acceptance_quality_checklist.csv`](../results/research/decision_v3/ledgers/05_acceptance_quality_checklist.csv) |
| 修改 | [`results/research/decision_v3/ledgers/06_budget_route_summary.xlsx`](../results/research/decision_v3/ledgers/06_budget_route_summary.xlsx) |
| 修改 | [`results/research/decision_v3/manifest.json`](../results/research/decision_v3/manifest.json) |
| 修改 | [`results/research/decision_v3/matched_baseline_duel.csv`](../results/research/decision_v3/matched_baseline_duel.csv) |
| 修改 | [`results/research/decision_v3/matched_spend_audit.csv`](../results/research/decision_v3/matched_spend_audit.csv) |
| 修改 | [`results/research/decision_v3/pareto_budget_frontier.csv`](../results/research/decision_v3/pareto_budget_frontier.csv) |
| 修改 | [`results/research/decision_v3/safety_policy_sensitivity.csv`](../results/research/decision_v3/safety_policy_sensitivity.csv) |
| 修改 | [`results/research/decision_v3/scenario_sensitivity.csv`](../results/research/decision_v3/scenario_sensitivity.csv) |
| 修改 | [`results/research/decision_v3/smaa_contested_pairs.csv`](../results/research/decision_v3/smaa_contested_pairs.csv) |
| 修改 | [`results/research/decision_v3/smaa_rank_acceptability_matrix.parquet`](../results/research/decision_v3/smaa_rank_acceptability_matrix.parquet) |
| 修改 | [`results/research/decision_v3/smaa_rank_acceptability_matrix_W_interval.parquet`](../results/research/decision_v3/smaa_rank_acceptability_matrix_W_interval.parquet) |
| 修改 | [`results/research/decision_v3/smaa_rank_acceptability_matrix_W_uniform.parquet`](../results/research/decision_v3/smaa_rank_acceptability_matrix_W_uniform.parquet) |
| 修改 | [`results/research/decision_v3/smaa_unit_rankings.csv`](../results/research/decision_v3/smaa_unit_rankings.csv) |
| 修改 | [`results/research/decision_v3/unit_treatment_lcca.parquet`](../results/research/decision_v3/unit_treatment_lcca.parquet) |
| 修改 | [`results/research/decision_v3/within_unit_objective_spread.csv`](../results/research/decision_v3/within_unit_objective_spread.csv) |
| 修改 | [`results/research/knowledge_v4_1/combinatorial_voi_frontier.csv`](../results/research/knowledge_v4_1/combinatorial_voi_frontier.csv) |
| 修改 | [`results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.csv`](../results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.csv) |
| 修改 | [`results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.parquet`](../results/research/knowledge_v4_1/evidential_unit_matrix_v4_1.parquet) |
| 修改 | [`results/research/knowledge_v4_1/generalizability_multi_grade_validation.json`](../results/research/knowledge_v4_1/generalizability_multi_grade_validation.json) |
| 修改 | [`results/research/knowledge_v4_1/knowledge_v4_1_report.md`](../results/research/knowledge_v4_1/knowledge_v4_1_report.md) |
| 修改 | [`results/research/knowledge_v4_1/manifest.json`](../results/research/knowledge_v4_1/manifest.json) |
| 新增 | [`results/research/knowledge_v4_1/network_triage_queues_v4_1.csv`](../results/research/knowledge_v4_1/network_triage_queues_v4_1.csv) |
| 修改 | [`results/research/knowledge_v4_1/sensitivity.csv`](../results/research/knowledge_v4_1/sensitivity.csv) |
| 修改 | [`results/research/knowledge_v4_1/voi_workorder_preview.csv`](../results/research/knowledge_v4_1/voi_workorder_preview.csv) |
| 修改 | [`results/research/prediction_v3_1/aci_history.csv`](../results/research/prediction_v3_1/aci_history.csv) |
| 修改 | [`results/research/prediction_v3_1/bootstrap.csv`](../results/research/prediction_v3_1/bootstrap.csv) |
| 修改 | [`results/research/prediction_v3_1/forward_calibration_scores.parquet`](../results/research/prediction_v3_1/forward_calibration_scores.parquet) |
| 修改 | [`results/research/prediction_v3_1/known_stratum_coverage.csv`](../results/research/prediction_v3_1/known_stratum_coverage.csv) |
| 修改 | [`results/research/prediction_v3_1/manifest.json`](../results/research/prediction_v3_1/manifest.json) |
| 修改 | [`results/research/prediction_v3_1/markov_ipcw_sensitivity.csv`](../results/research/prediction_v3_1/markov_ipcw_sensitivity.csv) |
| 修改 | [`results/research/prediction_v3_1/posthoc_outcome_diagnostics.csv`](../results/research/prediction_v3_1/posthoc_outcome_diagnostics.csv) |
| 修改 | [`results/research/prediction_v3_1/pqi_copula_comparison.csv`](../results/research/prediction_v3_1/pqi_copula_comparison.csv) |
| 修改 | [`results/research/prediction_v3_1/pqi_copulas.parquet`](../results/research/prediction_v3_1/pqi_copulas.parquet) |
| 修改 | [`results/research/prediction_v3_1/pred_v3_1_report.md`](../results/research/prediction_v3_1/pred_v3_1_report.md) |
| 修改 | [`results/research/prediction_v3_1/predictions.parquet`](../results/research/prediction_v3_1/predictions.parquet) |
| 修改 | [`results/research/prediction_v3_1/probability_scores.csv`](../results/research/prediction_v3_1/probability_scores.csv) |
| 修改 | [`results/research/prediction_v3_1/selection_lock.json`](../results/research/prediction_v3_1/selection_lock.json) |
| 新增 | [`results/research/prediction_v3_1/unconstrained_replay.csv`](../results/research/prediction_v3_1/unconstrained_replay.csv) |
| 修改 | [`results/research/prediction_v3_2/ablation.csv`](../results/research/prediction_v3_2/ablation.csv) |
| 修改 | [`results/research/prediction_v3_2/calibration.csv`](../results/research/prediction_v3_2/calibration.csv) |
| 修改 | [`results/research/prediction_v3_2/construction_timing.csv`](../results/research/prediction_v3_2/construction_timing.csv) |
| 修改 | [`results/research/prediction_v3_2/crn_checks.csv`](../results/research/prediction_v3_2/crn_checks.csv) |
| 修改 | [`results/research/prediction_v3_2/figures/guangyun.png`](../results/research/prediction_v3_2/figures/guangyun.png) |
| 修改 | [`results/research/prediction_v3_2/figures/guangyun.svg`](../results/research/prediction_v3_2/figures/guangyun.svg) |
| 修改 | [`results/research/prediction_v3_2/figures/network.png`](../results/research/prediction_v3_2/figures/network.png) |
| 修改 | [`results/research/prediction_v3_2/figures/network.svg`](../results/research/prediction_v3_2/figures/network.svg) |
| 修改 | [`results/research/prediction_v3_2/figures/paired_validation.png`](../results/research/prediction_v3_2/figures/paired_validation.png) |
| 修改 | [`results/research/prediction_v3_2/figures/paired_validation.svg`](../results/research/prediction_v3_2/figures/paired_validation.svg) |
| 修改 | [`results/research/prediction_v3_2/groups.csv`](../results/research/prediction_v3_2/groups.csv) |
| 修改 | [`results/research/prediction_v3_2/guangyun_comparison.csv`](../results/research/prediction_v3_2/guangyun_comparison.csv) |
| 修改 | [`results/research/prediction_v3_2/manifest.json`](../results/research/prediction_v3_2/manifest.json) |
| 修改 | [`results/research/prediction_v3_2/operational_checks.csv`](../results/research/prediction_v3_2/operational_checks.csv) |
| 修改 | [`results/research/prediction_v3_2/operational_coverage.csv`](../results/research/prediction_v3_2/operational_coverage.csv) |
| 修改 | [`results/research/prediction_v3_2/path_checks.csv`](../results/research/prediction_v3_2/path_checks.csv) |
| 修改 | [`results/research/prediction_v3_2/policy_2024.csv`](../results/research/prediction_v3_2/policy_2024.csv) |
| 修改 | [`results/research/prediction_v3_2/pred_v3_2_report.md`](../results/research/prediction_v3_2/pred_v3_2_report.md) |
| 修改 | [`results/research/prediction_v3_2/pytest.txt`](../results/research/prediction_v3_2/pytest.txt) |
| 修改 | [`results/research/prediction_v3_2/selection_lock.json`](../results/research/prediction_v3_2/selection_lock.json) |
| 修改 | [`results/research/prediction_v3_2/sensitivity.csv`](../results/research/prediction_v3_2/sensitivity.csv) |
| 修改 | [`results/research/prediction_v3_2/sensitivity_checks.csv`](../results/research/prediction_v3_2/sensitivity_checks.csv) |
| 修改 | [`results/research/prediction_v3_2/spatial_validation.csv`](../results/research/prediction_v3_2/spatial_validation.csv) |
| 修改 | [`results/research/prediction_v3_2/synthetic_recovery.csv`](../results/research/prediction_v3_2/synthetic_recovery.csv) |
| 修改 | [`results/research/prediction_v3_2/treatment_receipts.json`](../results/research/prediction_v3_2/treatment_receipts.json) |
| 修改 | [`results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv`](../results/research/prediction_v3_2/v4_acceptance/acceptance_summary.csv) |
| 修改 | [`results/research/prediction_v3_2/v4_acceptance/cases_receipts.json`](../results/research/prediction_v3_2/v4_acceptance/cases_receipts.json) |
| 修改 | [`results/research/thesis_evaluation_v3/ablation_master_summary.csv`](../results/research/thesis_evaluation_v3/ablation_master_summary.csv) |
| 修改 | [`results/research/thesis_evaluation_v3/figure_audit.json`](../results/research/thesis_evaluation_v3/figure_audit.json) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.png`](../results/research/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.png) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.svg`](../results/research/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.svg) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.png`](../results/research/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.png) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.svg`](../results/research/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.svg) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.png`](../results/research/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.png) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.svg`](../results/research/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.svg) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.png`](../results/research/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.png) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.svg`](../results/research/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.svg) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.png`](../results/research/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.png) |
| 修改 | [`results/research/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.svg`](../results/research/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.svg) |
| 修改 | [`results/research/thesis_evaluation_v3/generalizability_master_audit.json`](../results/research/thesis_evaluation_v3/generalizability_master_audit.json) |
| 修改 | [`results/research/thesis_evaluation_v3/manifest.json`](../results/research/thesis_evaluation_v3/manifest.json) |
| 修改 | [`results/research/thesis_evaluation_v3/statistical_tests.json`](../results/research/thesis_evaluation_v3/statistical_tests.json) |
| 修改 | [`results/research/thesis_evaluation_v3/strict_equal_spend_certificates.csv`](../results/research/thesis_evaluation_v3/strict_equal_spend_certificates.csv) |
| 修改 | [`results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md`](../results/research/thesis_evaluation_v3/thesis_evaluation_v3_report.md) |
| 修改 | [`results/research/ui_audit_v3/manifest.json`](../results/research/ui_audit_v3/manifest.json) |
| 修改 | [`results/research/ui_audit_v3/ui_audit_v3_report.md`](../results/research/ui_audit_v3/ui_audit_v3_report.md) |

## 接续与进度

| 操作 | 路径 |
|---|---|
| 修改 | [`PROJECT_CONTEXT.md`](../PROJECT_CONTEXT.md) |
| 修改 | [`docs/progress.md`](../docs/progress.md) |
| 新增 | [`docs/remediation_20261215_files.md`](../docs/remediation_20261215_files.md) |

## 归档规则与诊断源码原件

| 操作 | 路径 |
|---|---|
| 修改 | [`archive/.gitignore`](../archive/.gitignore) |
| 新增 | [`archive/pre_p1_20261215/src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py`](../archive/pre_p1_20261215/src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py) |

## 整改前快照

| 操作 | 路径 |
|---|---|
| 新增 | [`archive/pre_remediation_20261215/SHA256SUMS`](../archive/pre_remediation_20261215/SHA256SUMS) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_1/operational_2025_v3_1.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_1/operational_2025_v3_1.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/annual_evidence.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/annual_evidence.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/assumption_envelope.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/assumption_envelope.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/censoring_by_cutoff.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/censoring_by_cutoff.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/forward_predictions.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/forward_predictions.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/model.json`](../archive/pre_remediation_20261215/data/prediction_v3_2/model.json) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/operational_2025.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/operational_2025.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/origin_posterior.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/origin_posterior.parquet) |
| 新增 | [`archive/pre_remediation_20261215/data/prediction_v3_2/treatment_registry.parquet`](../archive/pre_remediation_20261215/data/prediction_v3_2/treatment_registry.parquet) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/acceptance.json`](../archive/pre_remediation_20261215/decision_v3/acceptance.json) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/appendix_d_replay.json`](../archive/pre_remediation_20261215/decision_v3/appendix_d_replay.json) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/decision_v3_report.md`](../archive/pre_remediation_20261215/decision_v3/decision_v3_report.md) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/epsilon_pareto_grid.csv`](../archive/pre_remediation_20261215/decision_v3/epsilon_pareto_grid.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/excluded_options.csv`](../archive/pre_remediation_20261215/decision_v3/excluded_options.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/frontier_selected_options.parquet`](../archive/pre_remediation_20261215/decision_v3/frontier_selected_options.parquet) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/frozen_v2_replay.csv`](../archive/pre_remediation_20261215/decision_v3/frozen_v2_replay.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/generalizability_external_network.json`](../archive/pre_remediation_20261215/decision_v3/generalizability_external_network.json) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/ledgers/01_design_section_schedule.csv`](../archive/pre_remediation_20261215/decision_v3/ledgers/01_design_section_schedule.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/ledgers/02_safety_preemption_ledger.csv`](../archive/pre_remediation_20261215/decision_v3/ledgers/02_safety_preemption_ledger.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/ledgers/03_bridge_tunnel_special_ledger.csv`](../archive/pre_remediation_20261215/decision_v3/ledgers/03_bridge_tunnel_special_ledger.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/ledgers/04_field_testing_workorder.csv`](../archive/pre_remediation_20261215/decision_v3/ledgers/04_field_testing_workorder.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/ledgers/05_acceptance_quality_checklist.csv`](../archive/pre_remediation_20261215/decision_v3/ledgers/05_acceptance_quality_checklist.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/ledgers/06_budget_route_summary.xlsx`](../archive/pre_remediation_20261215/decision_v3/ledgers/06_budget_route_summary.xlsx) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/manifest.json`](../archive/pre_remediation_20261215/decision_v3/manifest.json) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/matched_baseline_duel.csv`](../archive/pre_remediation_20261215/decision_v3/matched_baseline_duel.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/matched_spend_audit.csv`](../archive/pre_remediation_20261215/decision_v3/matched_spend_audit.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/network_candidates.csv`](../archive/pre_remediation_20261215/decision_v3/network_candidates.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/pareto_budget_frontier.csv`](../archive/pre_remediation_20261215/decision_v3/pareto_budget_frontier.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/pending_field_reinspection_queue.csv`](../archive/pre_remediation_20261215/decision_v3/pending_field_reinspection_queue.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/safety_policy_sensitivity.csv`](../archive/pre_remediation_20261215/decision_v3/safety_policy_sensitivity.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/scenario_sensitivity.csv`](../archive/pre_remediation_20261215/decision_v3/scenario_sensitivity.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/smaa_contested_pairs.csv`](../archive/pre_remediation_20261215/decision_v3/smaa_contested_pairs.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/smaa_rank_acceptability_matrix.parquet`](../archive/pre_remediation_20261215/decision_v3/smaa_rank_acceptability_matrix.parquet) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/smaa_rank_acceptability_matrix_W_interval.parquet`](../archive/pre_remediation_20261215/decision_v3/smaa_rank_acceptability_matrix_W_interval.parquet) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/smaa_rank_acceptability_matrix_W_uniform.parquet`](../archive/pre_remediation_20261215/decision_v3/smaa_rank_acceptability_matrix_W_uniform.parquet) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/smaa_unit_rankings.csv`](../archive/pre_remediation_20261215/decision_v3/smaa_unit_rankings.csv) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/standard_anchors.json`](../archive/pre_remediation_20261215/decision_v3/standard_anchors.json) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/unit_treatment_lcca.parquet`](../archive/pre_remediation_20261215/decision_v3/unit_treatment_lcca.parquet) |
| 新增 | [`archive/pre_remediation_20261215/decision_v3/within_unit_objective_spread.csv`](../archive/pre_remediation_20261215/decision_v3/within_unit_objective_spread.csv) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/boundary_convention_comparison.json`](../archive/pre_remediation_20261215/knowledge_v4_1/boundary_convention_comparison.json) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/combinatorial_voi_frontier.csv`](../archive/pre_remediation_20261215/knowledge_v4_1/combinatorial_voi_frontier.csv) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/evidential_unit_matrix_v4_1.csv`](../archive/pre_remediation_20261215/knowledge_v4_1/evidential_unit_matrix_v4_1.csv) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/evidential_unit_matrix_v4_1.parquet`](../archive/pre_remediation_20261215/knowledge_v4_1/evidential_unit_matrix_v4_1.parquet) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/generalizability_multi_grade_validation.json`](../archive/pre_remediation_20261215/knowledge_v4_1/generalizability_multi_grade_validation.json) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/knowledge_v4_1_report.md`](../archive/pre_remediation_20261215/knowledge_v4_1/knowledge_v4_1_report.md) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/manifest.json`](../archive/pre_remediation_20261215/knowledge_v4_1/manifest.json) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/normative_audit_v4_1.json`](../archive/pre_remediation_20261215/knowledge_v4_1/normative_audit_v4_1.json) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/pcst_graph_ablation_v4_1.csv`](../archive/pre_remediation_20261215/knowledge_v4_1/pcst_graph_ablation_v4_1.csv) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/sensitivity.csv`](../archive/pre_remediation_20261215/knowledge_v4_1/sensitivity.csv) |
| 新增 | [`archive/pre_remediation_20261215/knowledge_v4_1/voi_workorder_preview.csv`](../archive/pre_remediation_20261215/knowledge_v4_1/voi_workorder_preview.csv) |
| 新增 | [`archive/pre_remediation_20261215/mainline_sha256.json`](../archive/pre_remediation_20261215/mainline_sha256.json) |
| 新增 | [`archive/pre_remediation_20261215/manifests.py`](../archive/pre_remediation_20261215/manifests.py) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/acceptance.json`](../archive/pre_remediation_20261215/prediction_v3_1/acceptance.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/aci_history.csv`](../archive/pre_remediation_20261215/prediction_v3_1/aci_history.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/aci_weight_ablation.csv`](../archive/pre_remediation_20261215/prediction_v3_1/aci_weight_ablation.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/bootstrap.csv`](../archive/pre_remediation_20261215/prediction_v3_1/bootstrap.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/branches.csv`](../archive/pre_remediation_20261215/prediction_v3_1/branches.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/donor_gate.csv`](../archive/pre_remediation_20261215/prediction_v3_1/donor_gate.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/donor_oof.parquet`](../archive/pre_remediation_20261215/prediction_v3_1/donor_oof.parquet) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/forward_calibration_scores.parquet`](../archive/pre_remediation_20261215/prediction_v3_1/forward_calibration_scores.parquet) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/generalizability_external_panel.json`](../archive/pre_remediation_20261215/prediction_v3_1/generalizability_external_panel.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/known_stratum_coverage.csv`](../archive/pre_remediation_20261215/prediction_v3_1/known_stratum_coverage.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/loro_comparison.csv`](../archive/pre_remediation_20261215/prediction_v3_1/loro_comparison.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/loro_predictions.parquet`](../archive/pre_remediation_20261215/prediction_v3_1/loro_predictions.parquet) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/low_fallback_ablation.csv`](../archive/pre_remediation_20261215/prediction_v3_1/low_fallback_ablation.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/manifest.json`](../archive/pre_remediation_20261215/prediction_v3_1/manifest.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/markov_ipcw_sensitivity.csv`](../archive/pre_remediation_20261215/prediction_v3_1/markov_ipcw_sensitivity.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/operational_ood.csv`](../archive/pre_remediation_20261215/prediction_v3_1/operational_ood.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/partitions.csv`](../archive/pre_remediation_20261215/prediction_v3_1/partitions.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/posthoc_outcome_diagnostics.csv`](../archive/pre_remediation_20261215/prediction_v3_1/posthoc_outcome_diagnostics.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/pqi_copula_comparison.csv`](../archive/pre_remediation_20261215/prediction_v3_1/pqi_copula_comparison.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/pqi_copulas.parquet`](../archive/pre_remediation_20261215/prediction_v3_1/pqi_copulas.parquet) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/pred_v3_1_report.md`](../archive/pre_remediation_20261215/prediction_v3_1/pred_v3_1_report.md) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/predictions.parquet`](../archive/pre_remediation_20261215/prediction_v3_1/predictions.parquet) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/probability_scores.csv`](../archive/pre_remediation_20261215/prediction_v3_1/probability_scores.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/rolling_validation.csv`](../archive/pre_remediation_20261215/prediction_v3_1/rolling_validation.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_1/selection_lock.json`](../archive/pre_remediation_20261215/prediction_v3_1/selection_lock.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/ablation.csv`](../archive/pre_remediation_20261215/prediction_v3_2/ablation.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/audit_reconciliation.csv`](../archive/pre_remediation_20261215/prediction_v3_2/audit_reconciliation.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/backtest_coverage.csv`](../archive/pre_remediation_20261215/prediction_v3_2/backtest_coverage.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/calibration.csv`](../archive/pre_remediation_20261215/prediction_v3_2/calibration.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/case_evidence.csv`](../archive/pre_remediation_20261215/prediction_v3_2/case_evidence.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/construction_timing.csv`](../archive/pre_remediation_20261215/prediction_v3_2/construction_timing.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/crn_checks.csv`](../archive/pre_remediation_20261215/prediction_v3_2/crn_checks.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/evidence_groups.csv`](../archive/pre_remediation_20261215/prediction_v3_2/evidence_groups.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/evidence_recount.csv`](../archive/pre_remediation_20261215/prediction_v3_2/evidence_recount.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/evidence_selection.png`](../archive/pre_remediation_20261215/prediction_v3_2/figures/evidence_selection.png) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/evidence_selection.svg`](../archive/pre_remediation_20261215/prediction_v3_2/figures/evidence_selection.svg) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/guangyun.png`](../archive/pre_remediation_20261215/prediction_v3_2/figures/guangyun.png) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/guangyun.svg`](../archive/pre_remediation_20261215/prediction_v3_2/figures/guangyun.svg) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/network.png`](../archive/pre_remediation_20261215/prediction_v3_2/figures/network.png) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/network.svg`](../archive/pre_remediation_20261215/prediction_v3_2/figures/network.svg) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/paired_validation.png`](../archive/pre_remediation_20261215/prediction_v3_2/figures/paired_validation.png) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/figures/paired_validation.svg`](../archive/pre_remediation_20261215/prediction_v3_2/figures/paired_validation.svg) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/groups.csv`](../archive/pre_remediation_20261215/prediction_v3_2/groups.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/guangyun_comparison.csv`](../archive/pre_remediation_20261215/prediction_v3_2/guangyun_comparison.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/ipcw.csv`](../archive/pre_remediation_20261215/prediction_v3_2/ipcw.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/manifest.json`](../archive/pre_remediation_20261215/prediction_v3_2/manifest.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/observation_anchor.csv`](../archive/pre_remediation_20261215/prediction_v3_2/observation_anchor.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/operational_checks.csv`](../archive/pre_remediation_20261215/prediction_v3_2/operational_checks.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/operational_coverage.csv`](../archive/pre_remediation_20261215/prediction_v3_2/operational_coverage.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/patch_by_batch.csv`](../archive/pre_remediation_20261215/prediction_v3_2/patch_by_batch.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/patch_by_year.csv`](../archive/pre_remediation_20261215/prediction_v3_2/patch_by_year.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/patch_headers.csv`](../archive/pre_remediation_20261215/prediction_v3_2/patch_headers.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/path_checks.csv`](../archive/pre_remediation_20261215/prediction_v3_2/path_checks.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/policy_2021.csv`](../archive/pre_remediation_20261215/prediction_v3_2/policy_2021.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/policy_2022.csv`](../archive/pre_remediation_20261215/prediction_v3_2/policy_2022.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/policy_2023.csv`](../archive/pre_remediation_20261215/prediction_v3_2/policy_2023.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/policy_2024.csv`](../archive/pre_remediation_20261215/prediction_v3_2/policy_2024.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/pred_v3_2_report.md`](../archive/pre_remediation_20261215/prediction_v3_2/pred_v3_2_report.md) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/pytest.txt`](../archive/pre_remediation_20261215/prediction_v3_2/pytest.txt) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/quality_review.csv`](../archive/pre_remediation_20261215/prediction_v3_2/quality_review.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/screenshots/v4_desktop_1440x900.png`](../archive/pre_remediation_20261215/prediction_v3_2/screenshots/v4_desktop_1440x900.png) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/screenshots/v4_mobile_390x844.png`](../archive/pre_remediation_20261215/prediction_v3_2/screenshots/v4_mobile_390x844.png) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/selection.csv`](../archive/pre_remediation_20261215/prediction_v3_2/selection.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/selection_lock.json`](../archive/pre_remediation_20261215/prediction_v3_2/selection_lock.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/sensitivity.csv`](../archive/pre_remediation_20261215/prediction_v3_2/sensitivity.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/sensitivity_checks.csv`](../archive/pre_remediation_20261215/prediction_v3_2/sensitivity_checks.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/spatial_splits.csv`](../archive/pre_remediation_20261215/prediction_v3_2/spatial_splits.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/spatial_validation.csv`](../archive/pre_remediation_20261215/prediction_v3_2/spatial_validation.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/standard_review.csv`](../archive/pre_remediation_20261215/prediction_v3_2/standard_review.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/synthetic_recovery.csv`](../archive/pre_remediation_20261215/prediction_v3_2/synthetic_recovery.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/treatment_descriptive_2025.csv`](../archive/pre_remediation_20261215/prediction_v3_2/treatment_descriptive_2025.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/treatment_receipts.json`](../archive/pre_remediation_20261215/prediction_v3_2/treatment_receipts.json) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/treatment_support.csv`](../archive/pre_remediation_20261215/prediction_v3_2/treatment_support.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/v4_acceptance/acceptance_summary.csv`](../archive/pre_remediation_20261215/prediction_v3_2/v4_acceptance/acceptance_summary.csv) |
| 新增 | [`archive/pre_remediation_20261215/prediction_v3_2/v4_acceptance/cases_receipts.json`](../archive/pre_remediation_20261215/prediction_v3_2/v4_acceptance/cases_receipts.json) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/ablation_master_summary.csv`](../archive/pre_remediation_20261215/thesis_evaluation_v3/ablation_master_summary.csv) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figure_audit.json`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figure_audit.json) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_1_deontic_screening_and_pcst.png`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_1_deontic_screening_and_pcst.png) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_1_deontic_screening_and_pcst.svg`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_1_deontic_screening_and_pcst.svg) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.png`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.png) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.svg`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig3_2_combinatorial_voi_frontier.svg) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.png`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.png) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.svg`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_1_tail_calibration_and_coverage.svg) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.png`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.png) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.svg`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig4_2_loro_and_5yr_ipcw.svg) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.png`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.png) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.svg`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_1_sectional_milp_pareto_and_mix.svg) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.png`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.png) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.svg`](../archive/pre_remediation_20261215/thesis_evaluation_v3/figures/fig5_2_smaa_rank_heatmap_and_corridor.svg) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/generalizability_master_audit.json`](../archive/pre_remediation_20261215/thesis_evaluation_v3/generalizability_master_audit.json) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/manifest.json`](../archive/pre_remediation_20261215/thesis_evaluation_v3/manifest.json) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/statistical_tests.json`](../archive/pre_remediation_20261215/thesis_evaluation_v3/statistical_tests.json) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/strict_equal_spend_certificates.csv`](../archive/pre_remediation_20261215/thesis_evaluation_v3/strict_equal_spend_certificates.csv) |
| 新增 | [`archive/pre_remediation_20261215/thesis_evaluation_v3/thesis_evaluation_v3_report.md`](../archive/pre_remediation_20261215/thesis_evaluation_v3/thesis_evaluation_v3_report.md) |
| 新增 | [`archive/pre_remediation_20261215/ui_audit_v3/manifest.json`](../archive/pre_remediation_20261215/ui_audit_v3/manifest.json) |
| 新增 | [`archive/pre_remediation_20261215/ui_audit_v3/ui_audit_v3_report.md`](../archive/pre_remediation_20261215/ui_audit_v3/ui_audit_v3_report.md) |
| 新增 | [`archive/pre_remediation_20261215/ui_audit_v3/wcag_contrast_audit.json`](../archive/pre_remediation_20261215/ui_audit_v3/wcag_contrast_audit.json) |
