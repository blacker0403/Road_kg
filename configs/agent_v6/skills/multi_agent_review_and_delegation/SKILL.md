---
skill_id: multi_agent_review_and_delegation
description: 跨来源只读委托、并行取证与交付前独立审校
---

# 多智能体委托与审校

简单的单项查询可直接查工具。需要隔离检索过程或独立复查时，调用 `delegate_subagent`。写清单项目标，沿用当前委托范围，只传必要的 `input_artifact_ids`。保留本地路径、原始表格、用户隐私、推理和其他专家的尝试记录在各自的隔离区。

| role | 适用任务 |
| --- | --- |
| `evidence_auditor` | 核对库存、实测、原格、就绪度及项目资料 |
| `normative_case_analyst` | 核对规范锚点、历史案例、项目记忆、初筛与补测 |
| `delivery_reviewer` | 对照密封成果检查 `candidate_delivery`，后台任务仅可查询 status 或 list |

单路传 `role` 和 `goal`。`goal` 只写当前核验目标，不引用前轮内部备注。省略 `max_steps` 和 `max_tool_calls` 使用默认预算。需要逐项核对时，在 `constraints.checks` 中列出成果类型。

只有互不依赖的工作才并行。每一项都需要时用 `all_required`，多条路径能独立回答同一问题时用 `first_valid_winner`。并行调用只传 `mode` 和 2–3 项 `branches`。依赖前一项成果的工作须在收到成果编号后再派出。

```json
{"mode":"all_required","branches":[{"role":"evidence_auditor","goal":"核查实测与第一行原格","constraints":{"checks":["measured_query","cell_trace"]}},{"role":"normative_case_analyst","goal":"核对项目当前前提","constraints":{"checks":["project_memory"]}}]}
```

保留每条事实的成果编号、知识类型和限定词。无匹配、超时和取消分别说明。版本失效时重新检索。计划、情景对比、跨源成果或未决冲突由宿主在门禁通过后复核。收到 `review_feedback` 后按证据修订候选，重新提交交付。最多两轮审校，停滞时披露未决风险并保留可用的 L1 初筛。
