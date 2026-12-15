# 论文主线归档清单

2026-12-15　项目根目录为 `/Users/hut/project/Road_kg`。经授权将旧系统、阶段性产物和过渡文档原样移动到本目录。下文的源与目标均相对项目根目录。

共执行 **233 次同卷移动**，覆盖 **2,982 个文件，1,407,745,199 字节（1.311 GiB）**。大小按普通文件逻辑字节求和，含被移动目录中的隐藏文件与缓存。单独保存的 58 份迁移前版本、运行副本与新编制的清单不计入移动量。

每项移动前记录文件的 SHA-256、字节数、修改时间与 inode。移动前运行 `lsof -nP +D "$PWD/databases"`，无标准输出、无错误输出，退出码 1。移动后逐文件比对，原路径均已腾空。历史 SQLite 账本、WAL、SHM 和锁文件随目录一起移动。

**查阅入口**　[机器映射](relocations.json) · [逐文件映射与 SHA-256](FILE_INVENTORY.tsv) · [逐条 pickle 引用](pickle_references.txt) · [验证原始输出](VERIFICATION.md) · [迁移前交接文档](pre_slim/交接文档.md)

## 定位与恢复

1. 查找旧路径的最长匹配前缀，将其替换为下表目标，后缀保持原样。例：`results/research/agent_h3/<run_id>/options.csv` 对应 `archive/legacy_results/research/agent_h3/<run_id>/options.csv`。代码中的 `relocated(root, name)` 执行相同查找，`release_path(root, name)` 还会定位记录过的迁移前版本。

2. 恢复历史实验时在新的受控目录中按映射反向**复制**所需子树。保留归档原件，在独立目录放入对应版本的父包文件、共享资料、环境与配置。不可直接在主线覆盖同名文件。遇到同名目标先核对摘要。所有账本、盲评表和密钥继续遵守原权限与隔离要求。

3. 下例只恢复一份旧源码目录到新建临时目录。若要完整恢复，可用下方映射遍历所有移动项，跳过缓存，另将 `pre_slim/` 的已变更文件按原路径补入独立副本。临时目录内的测试与服务须使用独立状态。

```sh
restore_dir="$(mktemp -d /private/tmp/roadkg-restore.XXXXXX)"
mkdir -p "$restore_dir/src/pavement_knowledge"
cp -Rp archive/legacy_src/pavement_knowledge/prediction_v2 "$restore_dir/src/pavement_knowledge/"
cp -p src/pavement_knowledge/__init__.py archive/pre_slim/src/pavement_knowledge/config.py "$restore_dir/src/pavement_knowledge/"
```

4. 需要同时复算 B0/B1 时，F8 的 `--offline-full --with-legacy-baselines --out <新目录>` 在子进程中准备临时环境。默认 B2/B3 和 `--rebuild-report --out <独立副本目录>` 不需要加载任何历史包。原始基线数据留在本地，旧 Markdown 里的相对链接仍反映原版布局。

## 各类移动量

| 归档目录 | 移动项 | 文件 | 字节 |
|---|---:|---:|---:|
| `archive/legacy_app/` | 11 | 13 | 339,625 |
| `archive/legacy_configs/` | 16 | 31 | 122,784 |
| `archive/legacy_data/` | 4 | 55 | 24,701,959 |
| `archive/legacy_databases/` | 9 | 54 | 255,732,859 |
| `archive/legacy_docs/` | 28 | 43 | 718,843 |
| `archive/legacy_ontology/` | 15 | 15 | 295,430 |
| `archive/legacy_results/` | 52 | 2,144 | 1,115,220,779 |
| `archive/legacy_scripts/` | 23 | 116 | 1,850,078 |
| `archive/legacy_src/` | 26 | 384 | 5,779,460 |
| `archive/legacy_tests/` | 49 | 127 | 2,983,382 |
| **合计** | **233** | **2,982** | **1,407,745,199** |

实际 `results/research/` 含 46 个目录及一个隐藏文件。移出 39 个目录与 `.DS_Store` 后保留七个目录。顶层的 `__pycache__` 和 `.DS_Store` 也按前缀移动。归档的数据、数据库、私有结果与逐文件清册默认由本地保管，原先已由 Git 管理的 118 份结果仍可被 Git 识别。

## 目录对照

列出所有调整范围中的直接子项，包含隐藏项。末尾的 `/` 代表目录。未调整的根目录条目和虚拟环境不展开。新增根目录 `archive/`。

### `src/pavement_knowledge/`

迁移前（35）

```text
__init__.py
__pycache__/
agent/
agent_client/
agent_client_evaluation/
agent_evaluation/
agent_v3/
agent_v4/
alignment/
api/
audits/
cases/
config.py
decision_v2/
decision_v3/
evaluation/
graph/
ingestion/
knowledge_extraction/
knowledge_v3/
knowledge_v4/
knowledge_v4_1/
llm/
ontology/
prediction/
prediction_v2/
prediction_v3/
prediction_v3_1/
prediction_v3_2/
preprocessing/
reasoning/
research_v3_ui/
retrieval/
schemas/
thesis_evaluation_v3/
```

迁移后（10）

```text
__init__.py
agent_v4/
config.py
core/
decision_v3/
knowledge_v4_1/
prediction_v3_1/
prediction_v3_2/
research_v3_ui/
thesis_evaluation_v3/
```

### `app/`

迁移前（13）

```text
agent_v4/
annual_plan.css
annual_plan.js
dashboard.js
experiment_results.js
index.html
knowledge_graph.js
maintenance/
prediction_v2_panel.js
prediction_view.js
research_v2/
standard_graph.js
styles.css
```

迁移后（2）

```text
agent_v4/
research_v2/
```

### `scripts/`

迁移前（31）

```text
.DS_Store
__pycache__/
agent_client_evaluation.py
agent_evaluation.py
agent_h1.py
agent_h2.py
agent_h3.py
agent_h4.py
agent_harness.py
agent_v3/
agent_v4/
audit_research_v3_ui.py
audits/
build/
decision_v2/
decision_v3/
evaluate_agent_client_v2.py
experiments/
knowledge_service.py
knowledge_v3/
knowledge_v4/
knowledge_v4_1/
maintenance_client.py
prediction/
prediction_v2/
prediction_v3/
prediction_v3_1/
prediction_v3_2/
research_v3_workbench.py
start_maintenance_client.command
thesis_evaluation_v3/
```

迁移后（8）

```text
agent_v4/
audit_research_v3_ui.py
decision_v3/
knowledge_v4_1/
prediction_v3_1/
prediction_v3_2/
research_v3_workbench.py
thesis_evaluation_v3/
```

### `tests/`

迁移前（56）

```text
__pycache__/
agent/
agent_client/
agent_client_evaluation/
agent_evaluation/
agent_h1/
agent_h2/
agent_h3/
agent_h4/
agent_v3/
agent_v4/
audits/
decision/
decision_v2/
decision_v3/
knowledge_v3/
knowledge_v4/
knowledge_v4_1/
prediction/
prediction_v2/
prediction_v3/
prediction_v3_1/
prediction_v3_2/
research_v3_ui/
test_adaptive_fusion.py
test_alignment_experiment.py
test_applicability_rules.py
test_baseline_evaluation.py
test_baseline_preservation.py
test_case_library.py
test_case_retrieval.py
test_chunking_v2.py
test_data_audit.py
test_data_preprocessing.py
test_embedding_settings.py
test_four_module_case_review.py
test_four_module_execution.py
test_four_module_v2.py
test_graph_build.py
test_graph_queries.py
test_graph_reasoning.py
test_hybrid_retrieval.py
test_knowledge_api.py
test_knowledge_extraction.py
test_langchain_rag.py
test_llm_relation_extractor.py
test_model_worker.py
test_ontology_schema.py
test_query_assistant.py
test_research_demo.py
test_spatiotemporal_pipeline.py
test_standard_graph.py
test_standard_graph_api.py
test_standard_retrieval.py
test_temporal_robustness.py
thesis_evaluation_v3/
```

迁移后（7）

```text
agent_v4/
decision_v3/
knowledge_v4_1/
prediction_v3_1/
prediction_v3_2/
research_v3_ui/
thesis_evaluation_v3/
```

### `results/`

迁移前（13）

```text
.DS_Store
alignment/
audit/
cases/
delivery/
evaluation/
graph/
knowledge/
ontology/
preprocessing/
research/
retrieval/
standard_graph/
```

迁移后（1）

```text
research/
```

### `results/research/`

迁移前（47）

```text
.DS_Store
agent_client/
agent_client_evaluation/
agent_client_plan/
agent_client_review/
agent_client_upgrade/
agent_evaluation/
agent_h1/
agent_h2/
agent_h3/
agent_h3_scenarios/
agent_h4/
agent_h4_scenarios/
agent_harness_survey/
agent_v3/
agent_v4/
baseline_validation/
case_retrieval/
credibility_and_robustness/
decision_preconditions/
decision_v2/
decision_v3/
design_audit_f0/
four_module_case_review/
four_module_deepseek_calibration_v1/
four_module_evaluation/
four_module_evaluation_v2/
four_module_local_calibration/
graph_reasoning/
knowledge_fusion/
knowledge_v3/
knowledge_v4/
knowledge_v4_1/
markov_5yr_v2/
pci_recovery_audit_20261214/
performance_prediction/
prediction_v2/
prediction_v3/
prediction_v3_1/
prediction_v3_2/
provenance/
research_delivery/
retrieval_v2_eval/
spatiotemporal_alignment/
standard_retrieval/
thesis_evaluation_v3/
ui_audit_v3/
```

迁移后（7）

```text
agent_v4/
decision_v3/
knowledge_v4_1/
prediction_v3_1/
prediction_v3_2/
thesis_evaluation_v3/
ui_audit_v3/
```

### `configs/`

迁移前（23）

```text
agent/
agent_v3/
agent_v4/
decision_v2/
decision_v3/
evaluation.yaml
field_mapping.yaml
knowledge_v3/
knowledge_v4/
knowledge_v4_1/
prediction/
prediction_v2/
prediction_v3/
prediction_v3_1/
prediction_v3_2/
project.yaml
research/
research_results.yaml
research_v3_ui/
retrieval_weights.yaml
standard_graph.yaml
standardization.yaml
thesis_evaluation_v3/
```

迁移后（7）

```text
agent_v4/
decision_v3/
knowledge_v4_1/
prediction_v3_1/
prediction_v3_2/
research_v3_ui/
thesis_evaluation_v3/
```

### `databases/`

迁移前（11）

```text
agent/
agent_client/
agent_client_evaluation/
agent_evaluation/
agent_v4/
neo4j-2026-12-01T16-08-19.dump
p7_index/
p7_index_v2/
pavement_knowledge.duckdb
route_a_acceptance_index/
route_a_index/
```

迁移后（2）

```text
agent_v4/
pavement_knowledge.duckdb
```

### `data/`

迁移前（10）

```text
.DS_Store
benchmark/
prediction/
prediction_v2/
prediction_v3/
prediction_v3_1/
prediction_v3_2/
processed/
raw/
standard/
```

迁移后（7）

```text
operational_inputs/
prediction_v2/
prediction_v3_1/
prediction_v3_2/
processed/
raw/
standard/
```

### `ontology/`

迁移前（11）

```text
clause_edge_reviews.jsonl
clause_edge_reviews_v4.jsonl
clause_relations_schema.yaml
concept_dictionary.yaml
entities.yaml
mapping.yaml
ontology.json
properties.yaml
relationships.yaml
rules/
treatment_taxonomy.yaml
```

迁移后（3）

```text
clause_edge_reviews_v4.jsonl
rules/
treatment_taxonomy.yaml
```

### `ontology/rules/`

迁移前（9）

```text
conflict_rules.yaml
derived_knowledge_rules.yaml
docx_pending_rules.yaml
rule_dsl_schema.yaml
synthetic_examples.yaml
verified_standard_rules.yaml
verified_standard_rules_v2_approved.yaml
verified_standard_rules_v4.yaml
verified_standard_rules_v4_1.yaml
```

迁移后（2）

```text
verified_standard_rules_v4.yaml
verified_standard_rules_v4_1.yaml
```

### `docs/`

迁移前（33）

```text
.DS_Store
agent_adaptive_workflow.md
agent_client_plan/
agent_evaluation.md
agent_evaluation_protocol.md
agent_h0.md
agent_h1.md
agent_h2.md
agent_h3.md
agent_h4.md
agent_harness/
agent_harness_design.md
agent_harness_reuse.md
agent_multistandard_workflow.md
agent_orchestration.md
antigravity_pci_forecast_prompt.md
api_documentation.md
data_dictionary.md
demo_presentation_script.md
four_module_ablation_protocol.md
independent_evaluation_protocol.md
knowledge_layer_research_design.md
maintenance_agent_architecture.md
maintenance_client.md
ontology_design.md
prediction_input_preprocessing.md
prediction_v3_2_codex_prompt.md
progress.md
research_annotation_guidelines.md
research_plan.md
setup/
standard_graph.md
task_checklist.md
```

迁移后（5）

```text
api_documentation.md
data_dictionary.md
ontology_design.md
progress.md
research_plan.md
```

## 运行输入与保留项

`data/prediction_v2/` 的 5 个文件继续服务面板适配、运营观测、供体特征和清单核验。`ontology/rules/verified_standard_rules_v4.yaml` 由规则继承测试和规范原文审核直接读取。全部基准题集移入 `archive/legacy_data/benchmark/`。数据底表、原始资料、标准和工作区未迁移。

下列副本均按内容摘要核对。复制只为当前运行提供必要输入，原件保留在历史发布。

| 迁移前来源 | 当前副本 | 字节 |
|---|---|---:|
| `results/research/agent_h1/f8b202fe88d975c1b9989609/units.jsonl` | `data/operational_inputs/h1/units.jsonl` | 20,207,753 |
| `results/research/agent_h1/f8b202fe88d975c1b9989609/manifest.json` | `data/operational_inputs/h1/manifest.json` | 14,970 |
| `results/research/agent_h2/3589abc3c4096ac303594ea2/assessments.jsonl` | `data/operational_inputs/h2/assessments.jsonl` | 73,130,077 |
| `results/research/agent_h2/3589abc3c4096ac303594ea2/manifest.json` | `data/operational_inputs/h2/manifest.json` | 9,419 |
| `results/research/knowledge_v3/normative_snapshot_v3/clauses_v3.jsonl` | `data/operational_inputs/normative_snapshot_v3/clauses_v3.jsonl` | 6,893,588 |
| `configs/knowledge_v4/rule_layers.yaml` | `configs/knowledge_v4_1/prior_screening.yaml` | 808 |

另有两项提取。预测特征与 Markov 参数汇入 `configs/prediction_v3_1/forecast_primitives.yaml`。未打包候选池保存在 `data/operational_inputs/pcst_candidate_pools.json.gz`，采集范围与限制见[运行输入说明](../data/operational_inputs/README.md)。

## 完整移动映射

目录整棵移动，子项相对路径保持不变。逐文件清单包含每个子项的旧名、新名、字节数及 SHA-256。

### legacy_app

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `app/annual_plan.css` → `archive/legacy_app/annual_plan.css` | 1 | 5,946 |
| `app/annual_plan.js` → `archive/legacy_app/annual_plan.js` | 1 | 32,603 |
| `app/dashboard.js` → `archive/legacy_app/dashboard.js` | 1 | 51,079 |
| `app/experiment_results.js` → `archive/legacy_app/experiment_results.js` | 1 | 16,508 |
| `app/index.html` → `archive/legacy_app/index.html` | 1 | 22,696 |
| `app/knowledge_graph.js` → `archive/legacy_app/knowledge_graph.js` | 1 | 18,710 |
| `app/maintenance` → `archive/legacy_app/maintenance` | 3 | 98,717 |
| `app/prediction_v2_panel.js` → `archive/legacy_app/prediction_v2_panel.js` | 1 | 9,444 |
| `app/prediction_view.js` → `archive/legacy_app/prediction_view.js` | 1 | 21,527 |
| `app/standard_graph.js` → `archive/legacy_app/standard_graph.js` | 1 | 18,398 |
| `app/styles.css` → `archive/legacy_app/styles.css` | 1 | 43,997 |

### legacy_configs

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `configs/agent` → `archive/legacy_configs/agent` | 5 | 12,026 |
| `configs/agent_v3` → `archive/legacy_configs/agent_v3` | 1 | 1,453 |
| `configs/decision_v2` → `archive/legacy_configs/decision_v2` | 1 | 626 |
| `configs/evaluation.yaml` → `archive/legacy_configs/evaluation.yaml` | 1 | 531 |
| `configs/field_mapping.yaml` → `archive/legacy_configs/field_mapping.yaml` | 1 | 36,600 |
| `configs/knowledge_v3` → `archive/legacy_configs/knowledge_v3` | 1 | 832 |
| `configs/knowledge_v4` → `archive/legacy_configs/knowledge_v4` | 1 | 808 |
| `configs/prediction` → `archive/legacy_configs/prediction` | 6 | 10,275 |
| `configs/prediction_v2` → `archive/legacy_configs/prediction_v2` | 2 | 1,181 |
| `configs/prediction_v3` → `archive/legacy_configs/prediction_v3` | 1 | 542 |
| `configs/project.yaml` → `archive/legacy_configs/project.yaml` | 1 | 1,378 |
| `configs/research` → `archive/legacy_configs/research` | 6 | 18,572 |
| `configs/research_results.yaml` → `archive/legacy_configs/research_results.yaml` | 1 | 19,093 |
| `configs/retrieval_weights.yaml` → `archive/legacy_configs/retrieval_weights.yaml` | 1 | 2,668 |
| `configs/standard_graph.yaml` → `archive/legacy_configs/standard_graph.yaml` | 1 | 1,226 |
| `configs/standardization.yaml` → `archive/legacy_configs/standardization.yaml` | 1 | 14,973 |

### legacy_data

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `data/.DS_Store` → `archive/legacy_data/.DS_Store` | 1 | 12,292 |
| `data/benchmark` → `archive/legacy_data/benchmark` | 51 | 9,516,377 |
| `data/prediction` → `archive/legacy_data/prediction` | 2 | 7,657,508 |
| `data/prediction_v3` → `archive/legacy_data/prediction_v3` | 1 | 7,515,782 |

### legacy_databases

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `databases/agent` → `archive/legacy_databases/agent` | 12 | 1,528,260 |
| `databases/agent_client` → `archive/legacy_databases/agent_client` | 8 | 3,670,200 |
| `databases/agent_client_evaluation` → `archive/legacy_databases/agent_client_evaluation` | 8 | 5,853,184 |
| `databases/agent_evaluation` → `archive/legacy_databases/agent_evaluation` | 1 | 1,437,696 |
| `databases/neo4j-2026-12-01T16-08-19.dump` → `archive/legacy_databases/neo4j-2026-12-01T16-08-19.dump` | 1 | 89,181,403 |
| `databases/p7_index` → `archive/legacy_databases/p7_index` | 6 | 38,647,305 |
| `databases/p7_index_v2` → `archive/legacy_databases/p7_index_v2` | 6 | 38,120,175 |
| `databases/route_a_acceptance_index` → `archive/legacy_databases/route_a_acceptance_index` | 6 | 38,647,318 |
| `databases/route_a_index` → `archive/legacy_databases/route_a_index` | 6 | 38,647,318 |

### legacy_docs

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `docs/.DS_Store` → `archive/legacy_docs/.DS_Store` | 1 | 8,196 |
| `docs/agent_adaptive_workflow.md` → `archive/legacy_docs/agent_adaptive_workflow.md` | 1 | 13,072 |
| `docs/agent_client_plan` → `archive/legacy_docs/agent_client_plan` | 10 | 129,701 |
| `docs/agent_evaluation.md` → `archive/legacy_docs/agent_evaluation.md` | 1 | 7,171 |
| `docs/agent_evaluation_protocol.md` → `archive/legacy_docs/agent_evaluation_protocol.md` | 1 | 6,860 |
| `docs/agent_h0.md` → `archive/legacy_docs/agent_h0.md` | 1 | 8,701 |
| `docs/agent_h1.md` → `archive/legacy_docs/agent_h1.md` | 1 | 9,485 |
| `docs/agent_h2.md` → `archive/legacy_docs/agent_h2.md` | 1 | 10,321 |
| `docs/agent_h3.md` → `archive/legacy_docs/agent_h3.md` | 1 | 14,563 |
| `docs/agent_h4.md` → `archive/legacy_docs/agent_h4.md` | 1 | 16,876 |
| `docs/agent_harness` → `archive/legacy_docs/agent_harness` | 6 | 31,559 |
| `docs/agent_harness_design.md` → `archive/legacy_docs/agent_harness_design.md` | 1 | 37,610 |
| `docs/agent_harness_reuse.md` → `archive/legacy_docs/agent_harness_reuse.md` | 1 | 16,923 |
| `docs/agent_multistandard_workflow.md` → `archive/legacy_docs/agent_multistandard_workflow.md` | 1 | 34,774 |
| `docs/agent_orchestration.md` → `archive/legacy_docs/agent_orchestration.md` | 1 | 31,785 |
| `docs/antigravity_pci_forecast_prompt.md` → `archive/legacy_docs/antigravity_pci_forecast_prompt.md` | 1 | 10,995 |
| `docs/demo_presentation_script.md` → `archive/legacy_docs/demo_presentation_script.md` | 1 | 26,229 |
| `docs/four_module_ablation_protocol.md` → `archive/legacy_docs/four_module_ablation_protocol.md` | 1 | 22,849 |
| `docs/independent_evaluation_protocol.md` → `archive/legacy_docs/independent_evaluation_protocol.md` | 1 | 7,371 |
| `docs/knowledge_layer_research_design.md` → `archive/legacy_docs/knowledge_layer_research_design.md` | 1 | 66,902 |
| `docs/maintenance_agent_architecture.md` → `archive/legacy_docs/maintenance_agent_architecture.md` | 1 | 55,846 |
| `docs/maintenance_client.md` → `archive/legacy_docs/maintenance_client.md` | 1 | 7,665 |
| `docs/prediction_input_preprocessing.md` → `archive/legacy_docs/prediction_input_preprocessing.md` | 1 | 45,239 |
| `docs/prediction_v3_2_codex_prompt.md` → `archive/legacy_docs/prediction_v3_2_codex_prompt.md` | 1 | 12,155 |
| `docs/research_annotation_guidelines.md` → `archive/legacy_docs/research_annotation_guidelines.md` | 1 | 6,893 |
| `docs/setup` → `archive/legacy_docs/setup` | 2 | 33,517 |
| `docs/standard_graph.md` → `archive/legacy_docs/standard_graph.md` | 1 | 4,484 |
| `docs/task_checklist.md` → `archive/legacy_docs/task_checklist.md` | 1 | 41,101 |

### legacy_ontology

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `ontology/clause_edge_reviews.jsonl` → `archive/legacy_ontology/clause_edge_reviews.jsonl` | 1 | 21,651 |
| `ontology/clause_relations_schema.yaml` → `archive/legacy_ontology/clause_relations_schema.yaml` | 1 | 3,211 |
| `ontology/concept_dictionary.yaml` → `archive/legacy_ontology/concept_dictionary.yaml` | 1 | 18,257 |
| `ontology/entities.yaml` → `archive/legacy_ontology/entities.yaml` | 1 | 24,756 |
| `ontology/mapping.yaml` → `archive/legacy_ontology/mapping.yaml` | 1 | 6,867 |
| `ontology/ontology.json` → `archive/legacy_ontology/ontology.json` | 1 | 109,201 |
| `ontology/properties.yaml` → `archive/legacy_ontology/properties.yaml` | 1 | 5,210 |
| `ontology/relationships.yaml` → `archive/legacy_ontology/relationships.yaml` | 1 | 14,087 |
| `ontology/rules/conflict_rules.yaml` → `archive/legacy_ontology/rules/conflict_rules.yaml` | 1 | 21,438 |
| `ontology/rules/derived_knowledge_rules.yaml` → `archive/legacy_ontology/rules/derived_knowledge_rules.yaml` | 1 | 4,662 |
| `ontology/rules/docx_pending_rules.yaml` → `archive/legacy_ontology/rules/docx_pending_rules.yaml` | 1 | 22,446 |
| `ontology/rules/rule_dsl_schema.yaml` → `archive/legacy_ontology/rules/rule_dsl_schema.yaml` | 1 | 3,460 |
| `ontology/rules/synthetic_examples.yaml` → `archive/legacy_ontology/rules/synthetic_examples.yaml` | 1 | 2,100 |
| `ontology/rules/verified_standard_rules.yaml` → `archive/legacy_ontology/rules/verified_standard_rules.yaml` | 1 | 34,079 |
| `ontology/rules/verified_standard_rules_v2_approved.yaml` → `archive/legacy_ontology/rules/verified_standard_rules_v2_approved.yaml` | 1 | 4,005 |

### legacy_results

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `results/.DS_Store` → `archive/legacy_results/.DS_Store` | 1 | 8,196 |
| `results/alignment` → `archive/legacy_results/alignment` | 3 | 89,054 |
| `results/audit` → `archive/legacy_results/audit` | 4 | 509,622 |
| `results/cases` → `archive/legacy_results/cases` | 1 | 8,347 |
| `results/delivery` → `archive/legacy_results/delivery` | 7 | 545,432 |
| `results/evaluation` → `archive/legacy_results/evaluation` | 44 | 14,253,164 |
| `results/graph` → `archive/legacy_results/graph` | 7 | 200,313 |
| `results/knowledge` → `archive/legacy_results/knowledge` | 4 | 56,287 |
| `results/ontology` → `archive/legacy_results/ontology` | 4 | 62,086 |
| `results/preprocessing` → `archive/legacy_results/preprocessing` | 3 | 306,128 |
| `results/research/.DS_Store` → `archive/legacy_results/research/.DS_Store` | 1 | 10,244 |
| `results/research/agent_client` → `archive/legacy_results/research/agent_client` | 4 | 28,068 |
| `results/research/agent_client_evaluation` → `archive/legacy_results/research/agent_client_evaluation` | 683 | 12,146,222 |
| `results/research/agent_client_plan` → `archive/legacy_results/research/agent_client_plan` | 1 | 131,856 |
| `results/research/agent_client_review` → `archive/legacy_results/research/agent_client_review` | 3 | 372,166 |
| `results/research/agent_client_upgrade` → `archive/legacy_results/research/agent_client_upgrade` | 31 | 3,059,354 |
| `results/research/agent_evaluation` → `archive/legacy_results/research/agent_evaluation` | 21 | 2,269,223 |
| `results/research/agent_h1` → `archive/legacy_results/research/agent_h1` | 12 | 27,176,921 |
| `results/research/agent_h2` → `archive/legacy_results/research/agent_h2` | 16 | 101,675,257 |
| `results/research/agent_h3` → `archive/legacy_results/research/agent_h3` | 15 | 4,079,505 |
| `results/research/agent_h3_scenarios` → `archive/legacy_results/research/agent_h3_scenarios` | 6 | 20,716 |
| `results/research/agent_h4` → `archive/legacy_results/research/agent_h4` | 48 | 32,939,045 |
| `results/research/agent_h4_scenarios` → `archive/legacy_results/research/agent_h4_scenarios` | 12 | 57,930 |
| `results/research/agent_harness_survey` → `archive/legacy_results/research/agent_harness_survey` | 2 | 3,984 |
| `results/research/agent_v3` → `archive/legacy_results/research/agent_v3` | 10 | 444,839 |
| `results/research/baseline_validation` → `archive/legacy_results/research/baseline_validation` | 45 | 14,323,010 |
| `results/research/case_retrieval` → `archive/legacy_results/research/case_retrieval` | 18 | 1,723,219 |
| `results/research/credibility_and_robustness` → `archive/legacy_results/research/credibility_and_robustness` | 50 | 6,873,206 |
| `results/research/decision_preconditions` → `archive/legacy_results/research/decision_preconditions` | 1 | 928 |
| `results/research/decision_v2` → `archive/legacy_results/research/decision_v2` | 7 | 4,729,605 |
| `results/research/design_audit_f0` → `archive/legacy_results/research/design_audit_f0` | 9 | 144,628 |
| `results/research/four_module_case_review` → `archive/legacy_results/research/four_module_case_review` | 1 | 356 |
| `results/research/four_module_deepseek_calibration_v1` → `archive/legacy_results/research/four_module_deepseek_calibration_v1` | 27 | 78,634,965 |
| `results/research/four_module_evaluation` → `archive/legacy_results/research/four_module_evaluation` | 415 | 114,409,478 |
| `results/research/four_module_evaluation_v2` → `archive/legacy_results/research/four_module_evaluation_v2` | 36 | 9,697,933 |
| `results/research/four_module_local_calibration` → `archive/legacy_results/research/four_module_local_calibration` | 128 | 88,326,029 |
| `results/research/graph_reasoning` → `archive/legacy_results/research/graph_reasoning` | 19 | 1,013,217 |
| `results/research/knowledge_fusion` → `archive/legacy_results/research/knowledge_fusion` | 26 | 5,265,567 |
| `results/research/knowledge_v3` → `archive/legacy_results/research/knowledge_v3` | 16 | 28,130,748 |
| `results/research/knowledge_v4` → `archive/legacy_results/research/knowledge_v4` | 7 | 55,413,683 |
| `results/research/markov_5yr_v2` → `archive/legacy_results/research/markov_5yr_v2` | 16 | 145,883,614 |
| `results/research/pci_recovery_audit_20261214` → `archive/legacy_results/research/pci_recovery_audit_20261214` | 3 | 436,284 |
| `results/research/performance_prediction` → `archive/legacy_results/research/performance_prediction` | 84 | 143,466,667 |
| `results/research/prediction_v2` → `archive/legacy_results/research/prediction_v2` | 17 | 40,665,762 |
| `results/research/prediction_v3` → `archive/legacy_results/research/prediction_v3` | 21 | 48,456,484 |
| `results/research/provenance` → `archive/legacy_results/research/provenance` | 133 | 2,664,005 |
| `results/research/research_delivery` → `archive/legacy_results/research/research_delivery` | 29 | 1,162,471 |
| `results/research/retrieval_v2_eval` → `archive/legacy_results/research/retrieval_v2_eval` | 4 | 239,981 |
| `results/research/spatiotemporal_alignment` → `archive/legacy_results/research/spatiotemporal_alignment` | 17 | 12,091,386 |
| `results/research/standard_retrieval` → `archive/legacy_results/research/standard_retrieval` | 45 | 8,602,255 |
| `results/retrieval` → `archive/legacy_results/retrieval` | 4 | 278,365 |
| `results/standard_graph` → `archive/legacy_results/standard_graph` | 23 | 102,132,974 |

### legacy_scripts

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `scripts/.DS_Store` → `archive/legacy_scripts/.DS_Store` | 1 | 10,244 |
| `scripts/__pycache__` → `archive/legacy_scripts/__pycache__` | 1 | 5,748 |
| `scripts/agent_client_evaluation.py` → `archive/legacy_scripts/agent_client_evaluation.py` | 1 | 1,590 |
| `scripts/agent_evaluation.py` → `archive/legacy_scripts/agent_evaluation.py` | 1 | 1,588 |
| `scripts/agent_h1.py` → `archive/legacy_scripts/agent_h1.py` | 1 | 5,430 |
| `scripts/agent_h2.py` → `archive/legacy_scripts/agent_h2.py` | 1 | 4,158 |
| `scripts/agent_h3.py` → `archive/legacy_scripts/agent_h3.py` | 1 | 4,575 |
| `scripts/agent_h4.py` → `archive/legacy_scripts/agent_h4.py` | 1 | 4,701 |
| `scripts/agent_harness.py` → `archive/legacy_scripts/agent_harness.py` | 1 | 4,020 |
| `scripts/agent_v3` → `archive/legacy_scripts/agent_v3` | 2 | 14,932 |
| `scripts/audits` → `archive/legacy_scripts/audits` | 2 | 20,542 |
| `scripts/build` → `archive/legacy_scripts/build` | 13 | 24,047 |
| `scripts/decision_v2` → `archive/legacy_scripts/decision_v2` | 1 | 11,856 |
| `scripts/evaluate_agent_client_v2.py` → `archive/legacy_scripts/evaluate_agent_client_v2.py` | 1 | 31,189 |
| `scripts/experiments` → `archive/legacy_scripts/experiments` | 55 | 954,347 |
| `scripts/knowledge_service.py` → `archive/legacy_scripts/knowledge_service.py` | 1 | 4,300 |
| `scripts/knowledge_v3` → `archive/legacy_scripts/knowledge_v3` | 7 | 121,166 |
| `scripts/knowledge_v4` → `archive/legacy_scripts/knowledge_v4` | 1 | 11,328 |
| `scripts/maintenance_client.py` → `archive/legacy_scripts/maintenance_client.py` | 1 | 867 |
| `scripts/prediction` → `archive/legacy_scripts/prediction` | 16 | 507,520 |
| `scripts/prediction_v2` → `archive/legacy_scripts/prediction_v2` | 5 | 91,833 |
| `scripts/prediction_v3` → `archive/legacy_scripts/prediction_v3` | 1 | 13,204 |
| `scripts/start_maintenance_client.command` → `archive/legacy_scripts/start_maintenance_client.command` | 1 | 893 |

### legacy_src

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `src/pavement_knowledge/__pycache__` → `archive/legacy_src/pavement_knowledge/__pycache__` | 3 | 10,699 |
| `src/pavement_knowledge/agent` → `archive/legacy_src/pavement_knowledge/agent` | 72 | 798,492 |
| `src/pavement_knowledge/agent_client` → `archive/legacy_src/pavement_knowledge/agent_client` | 33 | 454,698 |
| `src/pavement_knowledge/agent_client_evaluation` → `archive/legacy_src/pavement_knowledge/agent_client_evaluation` | 11 | 148,580 |
| `src/pavement_knowledge/agent_evaluation` → `archive/legacy_src/pavement_knowledge/agent_evaluation` | 15 | 98,760 |
| `src/pavement_knowledge/agent_v3` → `archive/legacy_src/pavement_knowledge/agent_v3` | 7 | 78,176 |
| `src/pavement_knowledge/alignment` → `archive/legacy_src/pavement_knowledge/alignment` | 9 | 143,102 |
| `src/pavement_knowledge/api` → `archive/legacy_src/pavement_knowledge/api` | 10 | 211,509 |
| `src/pavement_knowledge/audits` → `archive/legacy_src/pavement_knowledge/audits` | 6 | 58,414 |
| `src/pavement_knowledge/cases` → `archive/legacy_src/pavement_knowledge/cases` | 2 | 87,374 |
| `src/pavement_knowledge/decision_v2` → `archive/legacy_src/pavement_knowledge/decision_v2` | 4 | 24,738 |
| `src/pavement_knowledge/evaluation` → `archive/legacy_src/pavement_knowledge/evaluation` | 30 | 569,583 |
| `src/pavement_knowledge/graph` → `archive/legacy_src/pavement_knowledge/graph` | 10 | 238,390 |
| `src/pavement_knowledge/ingestion` → `archive/legacy_src/pavement_knowledge/ingestion` | 10 | 254,158 |
| `src/pavement_knowledge/knowledge_extraction` → `archive/legacy_src/pavement_knowledge/knowledge_extraction` | 20 | 615,492 |
| `src/pavement_knowledge/knowledge_v3` → `archive/legacy_src/pavement_knowledge/knowledge_v3` | 22 | 201,190 |
| `src/pavement_knowledge/knowledge_v4` → `archive/legacy_src/pavement_knowledge/knowledge_v4` | 7 | 61,847 |
| `src/pavement_knowledge/llm` → `archive/legacy_src/pavement_knowledge/llm` | 6 | 29,577 |
| `src/pavement_knowledge/ontology` → `archive/legacy_src/pavement_knowledge/ontology` | 4 | 53,138 |
| `src/pavement_knowledge/prediction` → `archive/legacy_src/pavement_knowledge/prediction` | 30 | 468,363 |
| `src/pavement_knowledge/prediction_v2` → `archive/legacy_src/pavement_knowledge/prediction_v2` | 25 | 296,368 |
| `src/pavement_knowledge/prediction_v3` → `archive/legacy_src/pavement_knowledge/prediction_v3` | 6 | 61,154 |
| `src/pavement_knowledge/preprocessing` → `archive/legacy_src/pavement_knowledge/preprocessing` | 6 | 173,397 |
| `src/pavement_knowledge/reasoning` → `archive/legacy_src/pavement_knowledge/reasoning` | 4 | 78,436 |
| `src/pavement_knowledge/retrieval` → `archive/legacy_src/pavement_knowledge/retrieval` | 30 | 551,163 |
| `src/pavement_knowledge/schemas` → `archive/legacy_src/pavement_knowledge/schemas` | 2 | 12,662 |

### legacy_tests

| original_path → archive_path | 文件数 | 字节 |
|---|---:|---:|
| `tests/__pycache__` → `archive/legacy_tests/__pycache__` | 32 | 802,183 |
| `tests/agent` → `archive/legacy_tests/agent` | 4 | 21,275 |
| `tests/agent_client` → `archive/legacy_tests/agent_client` | 9 | 165,303 |
| `tests/agent_client_evaluation` → `archive/legacy_tests/agent_client_evaluation` | 2 | 27,834 |
| `tests/agent_evaluation` → `archive/legacy_tests/agent_evaluation` | 2 | 11,739 |
| `tests/agent_h1` → `archive/legacy_tests/agent_h1` | 3 | 24,867 |
| `tests/agent_h2` → `archive/legacy_tests/agent_h2` | 2 | 20,523 |
| `tests/agent_h3` → `archive/legacy_tests/agent_h3` | 5 | 33,085 |
| `tests/agent_h4` → `archive/legacy_tests/agent_h4` | 3 | 32,397 |
| `tests/agent_v3` → `archive/legacy_tests/agent_v3` | 1 | 15,444 |
| `tests/audits` → `archive/legacy_tests/audits` | 2 | 80,301 |
| `tests/decision` → `archive/legacy_tests/decision` | 1 | 10,544 |
| `tests/decision_v2` → `archive/legacy_tests/decision_v2` | 1 | 10,058 |
| `tests/knowledge_v3` → `archive/legacy_tests/knowledge_v3` | 8 | 266,876 |
| `tests/knowledge_v4` → `archive/legacy_tests/knowledge_v4` | 1 | 7,161 |
| `tests/prediction` → `archive/legacy_tests/prediction` | 13 | 820,185 |
| `tests/prediction_v2` → `archive/legacy_tests/prediction_v2` | 6 | 425,041 |
| `tests/prediction_v3` → `archive/legacy_tests/prediction_v3` | 1 | 13,241 |
| `tests/test_adaptive_fusion.py` → `archive/legacy_tests/test_adaptive_fusion.py` | 1 | 2,641 |
| `tests/test_alignment_experiment.py` → `archive/legacy_tests/test_alignment_experiment.py` | 1 | 4,801 |
| `tests/test_applicability_rules.py` → `archive/legacy_tests/test_applicability_rules.py` | 1 | 3,723 |
| `tests/test_baseline_evaluation.py` → `archive/legacy_tests/test_baseline_evaluation.py` | 1 | 3,923 |
| `tests/test_baseline_preservation.py` → `archive/legacy_tests/test_baseline_preservation.py` | 1 | 5,128 |
| `tests/test_case_library.py` → `archive/legacy_tests/test_case_library.py` | 1 | 6,638 |
| `tests/test_case_retrieval.py` → `archive/legacy_tests/test_case_retrieval.py` | 1 | 3,219 |
| `tests/test_chunking_v2.py` → `archive/legacy_tests/test_chunking_v2.py` | 1 | 3,324 |
| `tests/test_data_audit.py` → `archive/legacy_tests/test_data_audit.py` | 1 | 11,900 |
| `tests/test_data_preprocessing.py` → `archive/legacy_tests/test_data_preprocessing.py` | 1 | 7,841 |
| `tests/test_embedding_settings.py` → `archive/legacy_tests/test_embedding_settings.py` | 1 | 4,358 |
| `tests/test_four_module_case_review.py` → `archive/legacy_tests/test_four_module_case_review.py` | 1 | 3,062 |
| `tests/test_four_module_execution.py` → `archive/legacy_tests/test_four_module_execution.py` | 1 | 8,428 |
| `tests/test_four_module_v2.py` → `archive/legacy_tests/test_four_module_v2.py` | 1 | 21,984 |
| `tests/test_graph_build.py` → `archive/legacy_tests/test_graph_build.py` | 1 | 5,823 |
| `tests/test_graph_queries.py` → `archive/legacy_tests/test_graph_queries.py` | 1 | 1,954 |
| `tests/test_graph_reasoning.py` → `archive/legacy_tests/test_graph_reasoning.py` | 1 | 5,458 |
| `tests/test_hybrid_retrieval.py` → `archive/legacy_tests/test_hybrid_retrieval.py` | 1 | 9,997 |
| `tests/test_knowledge_api.py` → `archive/legacy_tests/test_knowledge_api.py` | 1 | 12,210 |
| `tests/test_knowledge_extraction.py` → `archive/legacy_tests/test_knowledge_extraction.py` | 1 | 9,904 |
| `tests/test_langchain_rag.py` → `archive/legacy_tests/test_langchain_rag.py` | 1 | 9,200 |
| `tests/test_llm_relation_extractor.py` → `archive/legacy_tests/test_llm_relation_extractor.py` | 1 | 2,948 |
| `tests/test_model_worker.py` → `archive/legacy_tests/test_model_worker.py` | 1 | 2,348 |
| `tests/test_ontology_schema.py` → `archive/legacy_tests/test_ontology_schema.py` | 1 | 6,229 |
| `tests/test_query_assistant.py` → `archive/legacy_tests/test_query_assistant.py` | 1 | 12,416 |
| `tests/test_research_demo.py` → `archive/legacy_tests/test_research_demo.py` | 1 | 1,761 |
| `tests/test_spatiotemporal_pipeline.py` → `archive/legacy_tests/test_spatiotemporal_pipeline.py` | 1 | 9,055 |
| `tests/test_standard_graph.py` → `archive/legacy_tests/test_standard_graph.py` | 1 | 6,549 |
| `tests/test_standard_graph_api.py` → `archive/legacy_tests/test_standard_graph_api.py` | 1 | 3,755 |
| `tests/test_standard_retrieval.py` → `archive/legacy_tests/test_standard_retrieval.py` | 1 | 2,531 |
| `tests/test_temporal_robustness.py` → `archive/legacy_tests/test_temporal_robustness.py` | 1 | 2,217 |

## 迁移前版本副本

以下 58 份文件合计 974,741 字节，来自改动前工作区，包含当时尚未提交的内容。`pre_slim/` 是原发布校验所需的长期保留目录。[主线清单](../configs/thesis_evaluation_v3/mainline_sha256.json)逐项登记这些副本的摘要，[release_path()](../src/pavement_knowledge/core/manifests.py) 仅按登记项解析原始字节。现行文件与用户新提交的审计快照另按工作区版本核对。

2026-12-15 复审时，在原 57 份文件之外补存旧版 `config.py`，用于 Pred-S4、五年 Markov 原始清单及显式请求 B0/B1 时的隔离加载。[复审前主线清单](mainline_sha256_before_review.json)单独保留，便于核对新增登记与原有 98 项归档和交付摘要。上述副本均不计入 233 个移动项。

| 工作区原路径 | 保留版本 | 字节 |
|---|---|---:|
| `AGENTS.md` | `archive/pre_slim/AGENTS.md` | 15,194 |
| `PROJECT_CONTEXT.md` | `archive/pre_slim/PROJECT_CONTEXT.md` | 71,870 |
| `README.md` | `archive/pre_slim/README.md` | 12,621 |
| `configs/agent_v4/agent_v4.yaml` | `archive/pre_slim/configs/agent_v4/agent_v4.yaml` | 1,565 |
| `configs/decision_v3/decision_v3.yaml` | `archive/pre_slim/configs/decision_v3/decision_v3.yaml` | 5,050 |
| `configs/knowledge_v4_1/knowledge_v4_1.yaml` | `archive/pre_slim/configs/knowledge_v4_1/knowledge_v4_1.yaml` | 8,363 |
| `scripts/agent_v4/evaluation_report.py` | `archive/pre_slim/scripts/agent_v4/evaluation_report.py` | 29,914 |
| `scripts/agent_v4/run_agent_v4_evaluation.py` | `archive/pre_slim/scripts/agent_v4/run_agent_v4_evaluation.py` | 13,416 |
| `scripts/audit_research_v3_ui.py` | `archive/pre_slim/scripts/audit_research_v3_ui.py` | 13,471 |
| `scripts/decision_v3/run_decision_v3_pipeline.py` | `archive/pre_slim/scripts/decision_v3/run_decision_v3_pipeline.py` | 31,868 |
| `scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py` | `archive/pre_slim/scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py` | 24,609 |
| `scripts/prediction_v3_1/run_pred_v3_1_experiments.py` | `archive/pre_slim/scripts/prediction_v3_1/run_pred_v3_1_experiments.py` | 12,105 |
| `scripts/prediction_v3_2/run_pred_v3_2_experiments.py` | `archive/pre_slim/scripts/prediction_v3_2/run_pred_v3_2_experiments.py` | 8,161 |
| `scripts/prediction_v3_2/run_v4_acceptance.py` | `archive/pre_slim/scripts/prediction_v3_2/run_v4_acceptance.py` | 9,225 |
| `scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py` | `archive/pre_slim/scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py` | 3,374 |
| `src/pavement_knowledge/agent_v4/data_onboarding.py` | `archive/pre_slim/src/pavement_knowledge/agent_v4/data_onboarding.py` | 15,653 |
| `src/pavement_knowledge/agent_v4/delivery.py` | `archive/pre_slim/src/pavement_knowledge/agent_v4/delivery.py` | 10,715 |
| `src/pavement_knowledge/agent_v4/forecast_inputs.py` | `archive/pre_slim/src/pavement_knowledge/agent_v4/forecast_inputs.py` | 3,864 |
| `src/pavement_knowledge/agent_v4/model_bundle.py` | `archive/pre_slim/src/pavement_knowledge/agent_v4/model_bundle.py` | 2,757 |
| `src/pavement_knowledge/agent_v4/server_uploads.py` | `archive/pre_slim/src/pavement_knowledge/agent_v4/server_uploads.py` | 5,449 |
| `src/pavement_knowledge/config.py` | `archive/pre_slim/src/pavement_knowledge/config.py` | 6,491 |
| `src/pavement_knowledge/decision_v3/engineering_ledger_exporter.py` | `archive/pre_slim/src/pavement_knowledge/decision_v3/engineering_ledger_exporter.py` | 24,209 |
| `src/pavement_knowledge/decision_v3/integrity.py` | `archive/pre_slim/src/pavement_knowledge/decision_v3/integrity.py` | 5,063 |
| `src/pavement_knowledge/decision_v3/lcca_catalog.py` | `archive/pre_slim/src/pavement_knowledge/decision_v3/lcca_catalog.py` | 13,819 |
| `src/pavement_knowledge/decision_v3/smaa_full_archive.py` | `archive/pre_slim/src/pavement_knowledge/decision_v3/smaa_full_archive.py` | 8,383 |
| `src/pavement_knowledge/knowledge_v4_1/deontic_screening.py` | `archive/pre_slim/src/pavement_knowledge/knowledge_v4_1/deontic_screening.py` | 9,686 |
| `src/pavement_knowledge/knowledge_v4_1/network_adapter.py` | `archive/pre_slim/src/pavement_knowledge/knowledge_v4_1/network_adapter.py` | 10,263 |
| `src/pavement_knowledge/knowledge_v4_1/pcst_packer.py` | `archive/pre_slim/src/pavement_knowledge/knowledge_v4_1/pcst_packer.py` | 12,076 |
| `src/pavement_knowledge/knowledge_v4_1/verbatim_audit_v4_1.py` | `archive/pre_slim/src/pavement_knowledge/knowledge_v4_1/verbatim_audit_v4_1.py` | 4,472 |
| `src/pavement_knowledge/prediction_v3_1/__init__.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_1/__init__.py` | 1,207 |
| `src/pavement_knowledge/prediction_v3_1/evaluation_v3_1.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_1/evaluation_v3_1.py` | 28,618 |
| `src/pavement_knowledge/prediction_v3_1/integrity.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_1/integrity.py` | 5,115 |
| `src/pavement_knowledge/prediction_v3_1/markov_ipcw_sensitivity.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_1/markov_ipcw_sensitivity.py` | 9,594 |
| `src/pavement_knowledge/prediction_v3_1/ood_route_gate.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_1/ood_route_gate.py` | 12,877 |
| `src/pavement_knowledge/prediction_v3_1/three_state_tail_model.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_1/three_state_tail_model.py` | 18,569 |
| `src/pavement_knowledge/prediction_v3_2/__init__.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_2/__init__.py` | 880 |
| `src/pavement_knowledge/prediction_v3_2/baselines.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_2/baselines.py` | 6,946 |
| `src/pavement_knowledge/prediction_v3_2/evidence.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_2/evidence.py` | 18,472 |
| `src/pavement_knowledge/prediction_v3_2/reporting.py` | `archive/pre_slim/src/pavement_knowledge/prediction_v3_2/reporting.py` | 34,893 |
| `src/pavement_knowledge/research_v3_ui/audit.py` | `archive/pre_slim/src/pavement_knowledge/research_v3_ui/audit.py` | 12,032 |
| `src/pavement_knowledge/research_v3_ui/evidence.py` | `archive/pre_slim/src/pavement_knowledge/research_v3_ui/evidence.py` | 6,908 |
| `src/pavement_knowledge/research_v3_ui/repository.py` | `archive/pre_slim/src/pavement_knowledge/research_v3_ui/repository.py` | 35,241 |
| `src/pavement_knowledge/thesis_evaluation_v3/__init__.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/__init__.py` | 909 |
| `src/pavement_knowledge/thesis_evaluation_v3/blind_cases.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/blind_cases.py` | 15,626 |
| `src/pavement_knowledge/thesis_evaluation_v3/blind_pack.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/blind_pack.py` | 18,009 |
| `src/pavement_knowledge/thesis_evaluation_v3/figures.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/figures.py` | 23,502 |
| `src/pavement_knowledge/thesis_evaluation_v3/generalizability_e2e.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/generalizability_e2e.py` | 23,769 |
| `src/pavement_knowledge/thesis_evaluation_v3/integrity.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/integrity.py` | 7,647 |
| `src/pavement_knowledge/thesis_evaluation_v3/prediction_stats.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/prediction_stats.py` | 20,932 |
| `src/pavement_knowledge/thesis_evaluation_v3/report.py` | `archive/pre_slim/src/pavement_knowledge/thesis_evaluation_v3/report.py` | 27,284 |
| `tests/agent_v4/test_wave1_tools.py` | `archive/pre_slim/tests/agent_v4/test_wave1_tools.py` | 49,014 |
| `tests/agent_v4/test_wave4_evaluation.py` | `archive/pre_slim/tests/agent_v4/test_wave4_evaluation.py` | 16,508 |
| `tests/decision_v3/test_decision_v3.py` | `archive/pre_slim/tests/decision_v3/test_decision_v3.py` | 36,258 |
| `tests/knowledge_v4_1/test_knowledge_v4_1.py` | `archive/pre_slim/tests/knowledge_v4_1/test_knowledge_v4_1.py` | 42,984 |
| `tests/prediction_v3_1/test_prediction_v3_1.py` | `archive/pre_slim/tests/prediction_v3_1/test_prediction_v3_1.py` | 31,844 |
| `tests/research_v3_ui/test_research_v3_ui.py` | `archive/pre_slim/tests/research_v3_ui/test_research_v3_ui.py` | 31,211 |
| `tests/thesis_evaluation_v3/test_thesis_evaluation_v3.py` | `archive/pre_slim/tests/thesis_evaluation_v3/test_thesis_evaluation_v3.py` | 23,223 |
| `交接文档.md` | `archive/pre_slim/交接文档.md` | 20,963 |
