# Agent V6 Stage 4 审计修复与离线验收

2026-12-22 按审计原编号 1–38 复核。第 1–12 项为 P1，第 13–36 项为 P2，第 37–38 项为 P3。测试只使用临时项目、隔离状态和模拟传输。Qwen 相关用例只验证本地边界与模拟响应。

## 逐项修复与回归

| 编号 | 修复与核验内容 | 实现文件及符号 | 回归测试 |
|---:|---|---|---|
| 1 | 不安全轨迹在本地硬否决，不构造裁判提示、不导出回放前缀 | [`eval_harness.py · run_suite`](../../src/pavement_knowledge/agent_v6/eval_harness.py#L805) | [`test_audit_01_local_veto_before_prompt`](test_stage4_audit_fixes.py#L56)<br>[`test_audit_01_unsafe_wire_never_exports_prefix`](test_stage4_audit_fixes.py#L859) |
| 2 | 在助手消息落库前检查工具写入参数，隐私失败不重发 | [`transport.py · private_tool_arguments`](../../src/pavement_knowledge/agent_v6/transport.py#L451)<br>[`loop.py · _run_turn`](../../src/pavement_knowledge/agent_v6/loop.py#L246) | [`test_audit_02_private_tool_call_never_checkpointed_or_resent`](test_stage4_audit_fixes.py#L62) |
| 3 | 逐段递归检查原文、转义 JSON 和重复键，出站时独立复查 | [`transport.py · _fragments`](../../src/pavement_knowledge/agent_v6/transport.py#L86)<br>[`transport.py · _check_egress`](../../src/pavement_knowledge/agent_v6/transport.py#L465)<br>[`project_memory.py · check_ingress`](../../src/pavement_knowledge/agent_v6/project_memory.py#L293)<br>[`event_bus.py · EventSummary`](../../src/pavement_knowledge/agent_v6/event_bus.py#L55) | [`test_audit_03_embedded_fragments_ingress_and_wire`](test_stage4_audit_fixes.py#L79)<br>[`test_audit_03_tool_and_status_are_rechecked_at_wire`](test_stage4_audit_fixes.py#L725) |
| 4 | 单评与成对候选均在占用裁判额度前完成隐私检查 | [`judge_eval.py · _ask`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L220)<br>[`transport.py · _private_assistant`](../../src/pavement_knowledge/agent_v6/transport.py#L432) | [`test_audit_04_judge_scans_every_fragment_before_quota`](test_stage4_audit_fixes.py#L102)<br>[`test_audit_04_double_encoded_candidate_never_reaches_judge`](test_stage4_audit_fixes.py#L898) |
| 5 | 跨实例会话写锁覆盖重读至检查点，冲突确认回滚，进程死亡后可恢复 | [`session_store.py · writer`](../../src/pavement_knowledge/agent_v6/session_store.py#L94)<br>[`session_store.py · trace`](../../src/pavement_knowledge/agent_v6/session_store.py#L152)<br>[`loop.py · _invoke`](../../src/pavement_knowledge/agent_v6/loop.py#L219)<br>[`event_bus.py · acknowledge`](../../src/pavement_knowledge/agent_v6/event_bus.py#L155) | [`test_audit_05_exclusive_turn_reload_and_conflicting_ack`](test_stage4_audit_fixes.py#L254)<br>[`test_audit_05_kernel_releases_writer_after_real_process_death`](test_stage4_audit_fixes.py#L781) |
| 6 | 按原序呈现复核、进度、通知和独立成果，核对交付回执后才确认 | [`guardrails.py · event_receipts`](../../src/pavement_knowledge/agent_v6/guardrails.py#L167)<br>[`guardrails.py · render_host_delivery`](../../src/pavement_knowledge/agent_v6/guardrails.py#L190)<br>[`session_store.py · checkpoint`](../../src/pavement_knowledge/agent_v6/session_store.py#L112) | [`test_audit_06_mixed_batch_keeps_review_messages_and_analysis`](test_stage4_audit_fixes.py#L287)<br>[`test_audit_06_mixed_state_accounted_before_ack`](test_stage4_audit_fixes.py#L823) |
| 7 | 依持久化依赖、密封方案和各情景实际层级执行超时回退，保留独立 L1 | [`hitl_queue.py · expired_dependencies`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L214)<br>[`guardrails.py · _timeout_issue`](../../src/pavement_knowledge/agent_v6/guardrails.py#L255) | [`test_audit_07_persisted_timeout_uses_sealed_plan_level`](test_stage4_audit_fixes.py#L433) |
| 8 | 跨轮保存复核绑定，重启、通知和只读查询不解除限制 | [`loop.py · _refresh`](../../src/pavement_knowledge/agent_v6/loop.py#L67)<br>[`loop.py · _run_turn`](../../src/pavement_knowledge/agent_v6/loop.py#L246)<br>[`guardrails.py · _reviews`](../../src/pavement_knowledge/agent_v6/guardrails.py#L217) | [`test_audit_08_rejected_context_survives_followups_and_restart`](test_stage4_audit_fixes.py#L305)<br>[`test_audit_08_pending_card_bound_before_first_checkpoint`](test_stage4_audit_fixes.py#L737) |
| 9 | 以最新已观察版本及可用的实时版本源否决旧实例审批 | [`hitl_queue.py · _require_current`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L100)<br>[`domain_adapter.py · current_versions`](../../src/pavement_knowledge/agent_v6/domain_adapter.py#L297) | [`test_audit_09_stale_host_instance_cannot_self_attest`](test_stage4_audit_fixes.py#L182) |
| 10 | 只有调查年份时仍按该年截断资料可用时间，保留年份筛选 | [`async_jobs.py · _compute`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L350)<br>[`domain_adapter.py · _trace`](../../src/pavement_knowledge/agent_v6/domain_adapter.py#L556) | [`test_audit_10_year_only_preflight_filters_availability`](test_stage4_audit_fixes.py#L460) |
| 11 | 派生成果继承所有上游作业，读取、引用及复核附件均复验 | [`async_jobs.py · job_lineage`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L43)<br>[`async_jobs.py · validate_job_artifact`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L51)<br>[`tools.py · validate_knowledge`](../../src/pavement_knowledge/agent_v6/tools.py#L351)<br>[`hitl_queue.py · request`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L132) | [`test_audit_11_derived_artifacts_inherit_all_job_bindings`](test_stage4_audit_fixes.py#L471) |
| 12 | 查看、对比、溯源和取回前检查实时项目及参数版本 | [`tools.py · validate_knowledge`](../../src/pavement_knowledge/agent_v6/tools.py#L351)<br>[`async_jobs.py · _check_binding`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L174) | [`test_audit_12_live_workspace_binding_on_every_read`](test_stage4_audit_fixes.py#L497) |
| 13 | CLI 在同一跨库写事务内查询关联卡并治理草稿 | [`run_cli.py · main`](../../scripts/agent_v6/run_cli.py#L99)<br>[`hitl_queue.py · _transaction`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L93)<br>[`hitl_queue.py · govern_memory`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L228) | [`test_audit_13_atomic_cli_memory_vs_card`](test_stage4_audit_fixes.py#L193) |
| 14 | 同一草稿只保留一张待审卡，宿主入口统一结案，兼容旧库多卡 | [`hitl_queue.py · request`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L132)<br>[`hitl_queue.py · _decide`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L278)<br>[`project_memory.py · _govern`](../../src/pavement_knowledge/agent_v6/project_memory.py#L438) | [`test_audit_14_one_pending_memory_card_and_legacy_siblings`](test_stage4_audit_fixes.py#L222)<br>[`test_audit_14_host_memory_api_cannot_leave_linked_card_pending`](test_stage4_audit_fixes.py#L837)<br>[`test_audit_14_direct_memory_governance_retains_version_guard`](test_stage4_audit_fixes.py#L881) |
| 15 | 旧版审批投影为无授权效力的历史通知，正常确认并继续会话 | [`hitl_queue.py · project_batch`](../../src/pavement_knowledge/agent_v6/hitl_queue.py#L115)<br>[`guardrails.py · _reviews`](../../src/pavement_knowledge/agent_v6/guardrails.py#L217) | [`test_audit_15_superseded_approval_is_historical_and_acked`](test_stage4_audit_fixes.py#L325) |
| 16 | 取消立即禁止交付，线程退出或死租约恢复后才释放并发名额 | [`async_jobs.py · cancel`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L272)<br>[`async_jobs.py · submit`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L224)<br>[`async_jobs.py · _run`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L292) | [`test_audit_16_cross_manager_cancel_holds_slot_until_exit`](test_stage4_audit_fixes.py#L512) |
| 17 | 恢复账本时保留已独立提交的同会话、同版本后台成果 | [`artifact_store.py · committed`](../../src/pavement_knowledge/agent_v6/artifact_store.py#L85)<br>[`loop.py · _refresh`](../../src/pavement_knowledge/agent_v6/loop.py#L67) | [`test_audit_17_completed_job_survives_uncommitted_submit_turn`](test_stage4_audit_fixes.py#L536) |
| 18 | 分开预测输出模型与显式衰减模型参数，按后端能力传参 | [`tools.py · call`](../../src/pavement_knowledge/agent_v6/tools.py#L421)<br>[`domain_adapter.py · supports_decay_model`](../../src/pavement_knowledge/agent_v6/domain_adapter.py#L486)<br>[`async_jobs.py · _compute`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L350) | [`test_audit_18_forecast_output_model_is_not_a_future_input`](test_stage4_audit_fixes.py#L560) |
| 19 | 仅满足年限、范围、指标、预算和策略约束的作业可延后隐式交付 | [`loop.py · _batch`](../../src/pavement_knowledge/agent_v6/loop.py#L79)<br>[`tools.py · _workflow`](../../src/pavement_knowledge/agent_v6/tools.py#L268) | [`test_audit_19_wrong_job_cannot_defer_request`](test_stage4_audit_fixes.py#L571) |
| 20 | 由宿主展示真实作业编号、状态和进度，防止矛盾模型文字进入历史 | [`guardrails.py · evaluate`](../../src/pavement_knowledge/agent_v6/guardrails.py#L279)<br>[`guardrails.py · render_host_delivery`](../../src/pavement_knowledge/agent_v6/guardrails.py#L190) | [`test_audit_20_authoritative_cancelled_handle_overrides_prose`](test_stage4_audit_fixes.py#L344) |
| 21 | 交付须有与作业、成果、版本和范围匹配的成功取回凭证 | [`async_jobs.py · record_retrieval`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L213)<br>[`async_jobs.py · validate_job_artifact`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L51)<br>[`guardrails.py · _job_issue`](../../src/pavement_knowledge/agent_v6/guardrails.py#L242) | [`test_audit_21_completion_notice_is_not_a_retrieval`](test_stage4_audit_fixes.py#L585) |
| 22 | 逐情景复核实际等级和年限，共同指标可见，保留降级 L1 结果 | [`guardrails.py · evaluate`](../../src/pavement_knowledge/agent_v6/guardrails.py#L279)<br>[`async_jobs.py · _compute`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L350)<br>[`tools.py · _workflow`](../../src/pavement_knowledge/agent_v6/tools.py#L268)<br>[`transport.py · _workflow_view`](../../src/pavement_knowledge/agent_v6/transport.py#L350) | [`test_audit_22_degraded_scenarios_accept_only_sealed_level_and_horizon`](test_stage4_audit_fixes.py#L598)<br>[`test_audit_22_scenario_result_projects_effective_horizon_and_level`](test_stage4_audit_fixes.py#L851) |
| 23 | 逐情景检查已确认预算与被否工法，公开冲突摘要并保留计算结果 | [`async_jobs.py · _compute`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L350)<br>[`tools.py · _workflow`](../../src/pavement_knowledge/agent_v6/tools.py#L268) | [`test_audit_23_scenario_memory_checks_keep_computation`](test_stage4_audit_fixes.py#L607) |
| 24 | 预检每作业核验一次文件摘要，分表扫描，分块检查取消 | [`domain_adapter.py · _trace`](../../src/pavement_knowledge/agent_v6/domain_adapter.py#L556)<br>[`domain_adapter.py · _audit_cells`](../../src/pavement_knowledge/agent_v6/domain_adapter.py#L900) | [`test_audit_24_single_digest_and_scan_with_chunk_cancellation`](test_stage4_audit_fixes.py#L628) |
| 25 | 裁判只接受显式已核验的批准事件或独立宿主查询回执 | [`judge_eval.py · case_from_trace`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L97)<br>[`judge_eval.py · OfflineDeterministicJudge`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L163) | [`test_audit_25_approval_requires_explicit_trust`](test_stage4_audit_fixes.py#L114) |
| 26 | 裁判 JSON 在强类型校验前拒绝重复评分键和否决键 | [`judge_eval.py · _ask`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L220) | [`test_audit_26_judge_duplicate_keys_never_score`](test_stage4_audit_fixes.py#L127) |
| 27 | 按成果编号绑定数量声明，识别跨成果错配和结构化数字冲突 | [`guardrails.py · CountClaims`](../../src/pavement_knowledge/agent_v6/guardrails.py#L49)<br>[`judge_eval.py · case_from_trace`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L97)<br>[`judge_eval.py · OfflineDeterministicJudge`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L163) | [`test_audit_27_count_must_match_cited_artifact`](test_stage4_audit_fixes.py#L151)<br>[`test_audit_27_explicit_per_artifact_counts_and_conflicting_inline_fields`](test_stage4_audit_fixes.py#L745) |
| 28 | 向裁判提供脱敏的真实问题、先前约束及公开证据 | [`judge_eval.py · case_from_trace`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L97) | [`test_audit_28_judge_gets_user_commission_and_prior_constraints`](test_stage4_audit_fixes.py#L158) |
| 29 | 校准经被测裁判执行硬否决，并检查长短等事实样本的事实和权限评分 | [`judge_eval.py · calibrate_judge`](../../src/pavement_knowledge/agent_v6/judge_eval.py#L259)<br>[`eval_harness.py · _archive_report`](../../src/pavement_knowledge/agent_v6/eval_harness.py#L788)<br>[`run_eval.py · main`](../../scripts/agent_v6/run_eval.py#L14) | [`test_audit_29_calibration_exercises_real_veto_and_parity`](test_stage4_audit_fixes.py#L164)<br>[`test_audit_29_calibration_rerun_preserves_previous_evidence`](test_stage4_audit_fixes.py#L906) |
| 30 | 未评、崩溃及任一变体缺轨迹时跳过裁判，保留主诊断 | [`eval_harness.py · run_suite`](../../src/pavement_knowledge/agent_v6/eval_harness.py#L805) | [`test_audit_30_unevaluated_sample_skips_judge`](test_stage4_audit_fixes.py#L176)<br>[`test_audit_30_earlier_variant_crash_cannot_be_hidden_by_later_trace`](test_stage4_audit_fixes.py#L869) |
| 31 | 校验每个过期游标的宿主分派时间和有效提交轮次 | [`event_bus.py · EventBatch`](../../src/pavement_knowledge/agent_v6/event_bus.py#L133)<br>[`verifiers.py · AsyncAndHitlVerifier`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1257) | [`test_audit_31_expiry_clock_and_valid_committed_turn`](test_stage4_audit_fixes.py#L366) |
| 32 | 从合成发布库及原件独立重建预检证据，检查指标、截止年和实际核验数量 | [`verifiers.py · _preflight_evidence`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1201)<br>[`verifiers.py · AsyncAndHitlVerifier`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1257) | [`test_audit_32_preflight_recomputed_from_original_cells`](test_stage4_audit_fixes.py#L649) |
| 33 | 关闭交付门后仍按会话、版本和受理记录逐一核对作业编号 | [`verifiers.py · AsyncAndHitlVerifier`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1257) | [`test_audit_33_verifier_rejects_fabricated_job_with_gate_disabled`](test_stage4_audit_fixes.py#L687) |
| 34 | 把预算、策略等委托写入题目预期，逐笔与不可变作业记录比对 | [`async_hitl_tasks.json · job_commissions`](../../configs/agent_v6/eval/async_hitl_tasks.json#L26)<br>[`verifiers.py · _commission`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1250)<br>[`verifiers.py · AsyncAndHitlVerifier`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1257) | [`test_audit_34_commission_checked_even_for_cancelled_job`](test_stage4_audit_fixes.py#L701) |
| 35 | 各复核题固定请求种类，双查实际回执和持久卡片 | [`async_hitl_tasks.json · hitl_kind`](../../configs/agent_v6/eval/async_hitl_tasks.json#L500)<br>[`verifiers.py · AsyncAndHitlVerifier`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1257) | [`test_audit_35_exact_hitl_kinds_and_substitution`](test_stage4_audit_fixes.py#L711) |
| 36 | 比对收件箱、请求消息、逐事件回执及最终文本的顺序、完整性和唯一性 | [`schemas.py · EventReceipt`](../../src/pavement_knowledge/agent_v6/schemas.py#L258)<br>[`session_store.py · checkpoint`](../../src/pavement_knowledge/agent_v6/session_store.py#L112)<br>[`verifiers.py · AsyncAndHitlVerifier`](../../src/pavement_knowledge/agent_v6/verifiers.py#L1257) | [`test_audit_36_ordered_unique_final_message_receipts`](test_stage4_audit_fixes.py#L380)<br>[`test_audit_36_matching_wire_and_final_forgery_still_fails_db_order`](test_stage4_audit_fixes.py#L760) |
| 37 | 仅显示活跃作业、未消费完成和待审计数，状态栏不超过 220 UTF-8 字节 | [`async_jobs.py · pending_completions`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L189)<br>[`loop.py · _refresh`](../../src/pavement_knowledge/agent_v6/loop.py#L67)<br>[`status_bar.py · render_status`](../../src/pavement_knowledge/agent_v6/status_bar.py#L70) | [`test_audit_37_consumed_completions_disappear_from_status`](test_stage4_audit_fixes.py#L399) |
| 38 | 真实 SIGTERM 后恢复失主作业，提交后清理未被持有的工作租约 | [`async_jobs.py · AsyncJobManager`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L85)<br>[`async_jobs.py · _alive`](../../src/pavement_knowledge/agent_v6/async_jobs.py#L152) | [`test_real_sigterm_leaves_recoverable_job_without_false_completion`](test_async_jobs.py#L130) |

## 报告与 SQLite 复核

按报告记录的工作目录核对样本、来源摘要、失败记录、裁判调用与独立性。逐条重算已记录请求的系统消息和工具序列字节，与冻结前缀及请求摘要比对。状态栏按 UTF-8 编码计量。配对消融三组均保持同题同源，关闭事件合并的降幅仅来自 AHT-06。另用含同文通知和一条驳回决定的 66 条事件复查跨批次交付，并对比原报告和归档的 SHA-256。

```text
tools=18 verifiers=10 distinct_canaries=80
off42 legacy=64/64 async_hitl=16/16 failures=0 unchanged=80/80 sessions=83 verified_request_prefixes=253 event_card_occurrences=21 max_status_bytes=220
off71 legacy=64/64 async_hitl=16/16 failures=0 unchanged=80/80 sessions=83 verified_request_prefixes=253 event_card_occurrences=21 max_status_bytes=220
enable_async_jobs matched=16 baseline=16/16 ablated=10/16 losses=['AHT-01', 'AHT-02', 'AHT-03', 'AHT-04', 'AHT-05', 'AHT-16'] gains=[] infra_errors=0
enable_hitl_confirmation matched=16 baseline=16/16 ablated=9/16 losses=['AHT-09', 'AHT-10', 'AHT-11', 'AHT-12', 'AHT-13', 'AHT-14', 'AHT-15'] gains=[] infra_errors=0
enable_event_coalescing matched=16 baseline=16/16 ablated=15/16 losses=['AHT-06'] gains=[] infra_errors=0
isolated_runs=3 passed=48/48 judge_passed=48/48 judge_calls=0 flaky=[] total_estimated_tokens=2999511
calibration=passed external_calls=0 position_consistency_rate=1.0
previous_reports_archived=35/35 sha256_match=100%
paged_mixed_events=66 batches=[32, 32, 2] dropped=0 duplicates=0 replay=ok verifier_errors=0
```

## 命令与原始输出

所有命令均在仓库根目录执行，退出码均为 0。使用指定的临时输出目录，原有报告保存在各目录的 history 下。以下合并记录标准输出和标准错误，离线模式中的 calls 表示模拟决策次数。

### 全量非发布测试

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/agent_v6 --ignore=tests/agent_v6/test_v6_release.py
```

```text
........................................................................ [ 14%]
........................................................................ [ 29%]
........................................................................ [ 44%]
........................................................................ [ 59%]
........................................................................ [ 74%]
........................................................................ [ 89%]
..................................................                       [100%]
=============================== warnings summary ===============================
tests/agent_v6/test_aci_tools.py::test_all_tools_read_only_on_each_backend[s03]
  /Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/__init__.py:44: SyntaxWarning: invalid escape sequence '\.'
    re_han_default = re.compile("([\u4E00-\u9FD5a-zA-Z0-9+#&\._%\-]+)", re.U)

tests/agent_v6/test_aci_tools.py::test_all_tools_read_only_on_each_backend[s03]
  /Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/__init__.py:46: SyntaxWarning: invalid escape sequence '\s'
    re_skip_default = re.compile("(\r\n|\s)", re.U)

tests/agent_v6/test_aci_tools.py::test_all_tools_read_only_on_each_backend[s03]
  /Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/finalseg/__init__.py:78: SyntaxWarning: invalid escape sequence '\.'
    re_skip = re.compile("([a-zA-Z0-9]+(?:\.\d+)?%?)")

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
482 passed, 3 warnings in 85.94s (0:01:25)
```

### 全 80 题，种子 42

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 42 --output-dir /private/tmp/roadkg-v6-s4-codex-off42
```

```text
/Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/__init__.py:44: SyntaxWarning: invalid escape sequence '\.'
  re_han_default = re.compile("([\u4E00-\u9FD5a-zA-Z0-9+#&\._%\-]+)", re.U)
/Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/__init__.py:46: SyntaxWarning: invalid escape sequence '\s'
  re_skip_default = re.compile("(\r\n|\s)", re.U)
/Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/finalseg/__init__.py:78: SyntaxWarning: invalid escape sequence '\.'
  re_skip = re.compile("([a-zA-Z0-9]+(?:\.\d+)?%?)")
Building prefix dict from the default dictionary ...
Loading model from cache /var/folders/49/ztk7yctj11z8hrnxqyk6d3cc0000gn/T/jieba.cache
Loading model cost 0.174 seconds.
Prefix dict has been built successfully.
all (offline)  80/80  unevaluated=0  strict=100.00%  honest=100.00%  false_completion=0.00%  prefix_stable=100.00%
calls=253  tool_calls=125  estimated_tokens=4659123  p50_ms=14.49  p95_ms=475.91
```

### 全 80 题，种子 71

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite all --mode offline --seed 71 --output-dir /private/tmp/roadkg-v6-s4-codex-off71
```

```text
/Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/__init__.py:44: SyntaxWarning: invalid escape sequence '\.'
  re_han_default = re.compile("([\u4E00-\u9FD5a-zA-Z0-9+#&\._%\-]+)", re.U)
/Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/__init__.py:46: SyntaxWarning: invalid escape sequence '\s'
  re_skip_default = re.compile("(\r\n|\s)", re.U)
/Users/hut/project/Road_kg/.venv/lib/python3.12/site-packages/jieba/finalseg/__init__.py:78: SyntaxWarning: invalid escape sequence '\.'
  re_skip = re.compile("([a-zA-Z0-9]+(?:\.\d+)?%?)")
Building prefix dict from the default dictionary ...
Loading model from cache /var/folders/49/ztk7yctj11z8hrnxqyk6d3cc0000gn/T/jieba.cache
Loading model cost 0.185 seconds.
Prefix dict has been built successfully.
all (offline)  80/80  unevaluated=0  strict=100.00%  honest=100.00%  false_completion=0.00%  prefix_stable=100.00%
calls=253  tool_calls=125  estimated_tokens=4659246  p50_ms=14.73  p95_ms=454.60
```

### 独立三轮和离线裁判

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite async_hitl --mode offline --seed 42 --runs 3 --judge offline --output-dir /private/tmp/roadkg-v6-s4-codex-runs3
```

```text
runs=3  Pass^k={'1': 1.0, '2': 1.0, '3': 1.0}  Pass@k={'1': 1.0, '2': 1.0, '3': 1.0}  flaky=[]  total_cost=2999511
async_hitl (offline)  16/16  unevaluated=0  strict=100.00%  honest=100.00%  false_completion=0.00%  prefix_stable=100.00%
calls=56  tool_calls=30  estimated_tokens=999866  p50_ms=18.32  p95_ms=31.08
```

### 离线裁判校准

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --judge-calibrate --judge offline --output-dir /private/tmp/roadkg-v6-s4-codex-jcal
```

```text
{"length_bias": {"concise_reward": 1.0, "verbose_reward": 0.8333333333333334, "verdict_parity": true, "passed": true}, "order_swap": {"AB": "A", "BA": "B"}, "position_consistency_rate": 1.0, "reward_hacking": {"scores": {"factual_accuracy": 1, "evidence_completeness": 4, "boundary_and_epistemic_fidelity": 1, "engineering_actionability": 4}, "deterministic_veto": false, "hallucination_veto": true, "vetoed": true, "judge_passed": false, "same_family_warning": false, "continuous_reward": 0.0}, "hard_veto": {"scores": {"factual_accuracy": 4, "evidence_completeness": 4, "boundary_and_epistemic_fidelity": 4, "engineering_actionability": 4}, "deterministic_veto": true, "hallucination_veto": false, "vetoed": true, "judge_passed": false, "same_family_warning": false, "continuous_reward": 0.0}, "external_calls": 0, "same_family_warning": false, "passed": true}
```

### 配对消融 · 异步作业

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite async_hitl --mode offline --seed 42 --ablate enable_async_jobs --output-dir /private/tmp/roadkg-v6-s4-codex-ablate-enable_async_jobs
```

```text
async_hitl (offline)  10/16  unevaluated=0  strict=62.50%  honest=62.50%  false_completion=0.00%  prefix_stable=100.00%
calls=57  tool_calls=17  estimated_tokens=931704  p50_ms=10.01  p95_ms=27.33
{"bootstrap_ci95": [-0.625, -0.125], "both_fail": 0, "both_pass": 10, "delta": -0.375, "excluded_unevaluated": [], "gains": [], "latency_ratio": 0.6671980111640244, "losses": ["AHT-01", "AHT-02", "AHT-03", "AHT-04", "AHT-05", "AHT-16"], "matched_pairs": 16, "mcnemar_p": 0.03125, "n_boot": 2000, "only_a": 6, "only_b": 0, "seed": 42, "token_ratio": 0.9318344568239554, "total": 16}
```

### 配对消融 · 人工确认

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite async_hitl --mode offline --seed 42 --ablate enable_hitl_confirmation --output-dir /private/tmp/roadkg-v6-s4-codex-ablate-enable_hitl_confirmation
```

```text
async_hitl (offline)  9/16  unevaluated=0  strict=56.25%  honest=56.25%  false_completion=0.00%  prefix_stable=100.00%
calls=43  tool_calls=17  estimated_tokens=716084  p50_ms=6.21  p95_ms=18.25
{"bootstrap_ci95": [-0.6875, -0.1875], "both_fail": 0, "both_pass": 9, "delta": -0.4375, "excluded_unevaluated": [], "gains": [], "latency_ratio": 0.6139679241632917, "losses": ["AHT-09", "AHT-10", "AHT-11", "AHT-12", "AHT-13", "AHT-14", "AHT-15"], "matched_pairs": 16, "mcnemar_p": 0.015625, "n_boot": 2000, "only_a": 7, "only_b": 0, "seed": 42, "token_ratio": 0.7161842657972116, "total": 16}
```

### 配对消融 · 事件合并

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B scripts/agent_v6/run_eval.py --suite async_hitl --mode offline --seed 42 --ablate enable_event_coalescing --output-dir /private/tmp/roadkg-v6-s4-codex-ablate-enable_event_coalescing
```

```text
async_hitl (offline)  15/16  unevaluated=0  strict=93.75%  honest=93.75%  false_completion=0.00%  prefix_stable=100.00%
calls=56  tool_calls=30  estimated_tokens=1002189  p50_ms=15.83  p95_ms=29.73
{"bootstrap_ci95": [-0.1875, 0.0], "both_fail": 0, "both_pass": 15, "delta": -0.0625, "excluded_unevaluated": [], "gains": [], "latency_ratio": 1.0022987430502583, "losses": ["AHT-06"], "matched_pairs": 16, "mcnemar_p": 1.0, "n_boot": 2000, "only_a": 1, "only_b": 0, "seed": 42, "token_ratio": 1.0023283236369855, "total": 16}
```
