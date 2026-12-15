"""Chapter 5. Reconcile x/z schedules, then distinguish equal ceilings from equal realized bills."""
from itertools import combinations
import json

import numpy as np
import pandas as pd
from scipy.special import entr
from scipy.stats import kendalltau

from pavement_knowledge.decision_v3 import load_catalog, load_config
from pavement_knowledge.decision_v3.experiments import GREEDY, OPT, REPLAY
from pavement_knowledge.decision_v3.lcca_catalog import AREA, RISK, SCORE, eligible
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from . import C, D2, ROOT, relative, unique_index

OPTIONS = C/"unit_treatment_lcca.parquet"
CFG = ROOT/"configs/decision_v3/decision_v3.yaml"
FRONT = C/"pareto_budget_frontier.csv"
DUEL = C/"matched_baseline_duel.csv"
SPEND = C/"matched_spend_audit.csv"
LEGACY = C/"frozen_v2_replay.csv"
HISTORICAL_OPTIONS = ROOT/load_config()["local"]["h3"]/"options.csv"
CANDIDATES = C/"network_candidates.csv"
KEYS = ["segment_id", "treatment_id"]


def historical(strategy):
    replay = pd.read_csv(LEGACY)
    frozen = pd.read_csv(D2/"pareto_budget_frontier.csv")
    old = unique_index(frozen[(frozen.strategy == strategy) & (frozen.objective == "risk_area_mitigated")],
                       "budget_yuan").sort_index()
    result = unique_index(replay[replay.strategy.eq(strategy)], "budget_yuan").sort_index()
    if not old.index.equals(result.index):
        raise ValueError("Historical budgets changed")
    np.testing.assert_allclose(old[["n_units", "isolated_100m", "cost_hi"]],
                               result[["n_units", "isolated_100m", "main_only_hi_yuan"]], rtol=0, atol=1e-6)
    choices = unique_index(pd.read_csv(HISTORICAL_OPTIONS), "互斥备选ID")
    for budget, row in old.iterrows():
        selected = choices.loc[json.loads(row.selected_option_ids)]
        if (not selected.单元ID.is_unique or selected[["单元ID", "工法ID"]].values.tolist()
                != json.loads(result.at[budget, "selected_keys"])):
            raise ValueError("Historical schedule differs from the original discrete selection")
        np.testing.assert_allclose(selected.主体试算上限元.sum(), row.cost_hi, rtol=0, atol=1e-6)
    return result


def strict_program(model, cost, fixed, route_limit):
    # Phase C already exposes lower bounds on arbitrary linear objectives.
    # Attach a local cost vector, identical to the upper-bound vector (including z).
    model.values["actual_bill"] = model.cost
    plan = model.solve(cost, fixed=fixed, route_limit=route_limit, floors={"actual_bill": cost})
    if plan is None or abs(plan.spend-cost) > 1e-6:
        raise ValueError("Strict realized-spend equality failed")
    return plan


def _duels(suite, cfg, out):
    archive = pd.read_csv(DUEL)
    tight = unique_index(pd.read_csv(SPEND), ["gap_mode", "budget_yuan"])
    main = unique_index(pd.read_csv(FRONT), ["gap_mode", "budget_yuan"])
    opts = eligible(pd.read_parquet(OPTIONS), cfg)
    historical_source = [LEGACY, D2/"pareto_budget_frontier.csv", HISTORICAL_OPTIONS]
    legacy = historical(suite.cfg["historical_strategy"])
    eps = suite.cfg["signal_tolerance"]
    expected = {(mode, b) for mode in cfg["gap_modes"] for b in cfg["budget_grid_yuan"]}
    if set(main.index) != expected or set(tight.index) != expected or set(
            archive.groupby(["gap_mode", "budget_yuan"]).groups) != expected:
        raise ValueError("Incomplete matched budget grid")
    certs = []
    paths = [DUEL, FRONT, SPEND, OPTIONS, CFG, ROOT/"src/pavement_knowledge/decision_v3/sectional_milp.py"]
    matched = ("同成本、最短长度与优先承诺，统一按净效益评价。旧目标重放沿用本期约束，"
               "冻结离散解仅用于碎片及结构对照。预算节点相关，不作独立显著性检验。")
    strict = ("Phase E 在归档可行集增加实际总费等式，变量费加每次进场费必须与该对照相等。"
              "沿用该档优先承诺和路线上限，最大化同一净效益，MIP 相对间隙设为零。")
    for mode, block in archive.groupby("gap_mode"):
        options = opts if cfg["gap_modes"][mode]["max_gap_bridge_m"] else opts[~opts.is_transition]
        model = SectionalMILP(options, mip_rel_gap=0)
        index = {key: i for i, key in enumerate(model.o[KEYS].itertuples(index=False, name=None))}
        cache = {}
        for budget, group in block.groupby("budget_yuan"):
            g = unique_index(group, "strategy")
            if set(g.index) != {OPT, REPLAY, *GREEDY} or not g.feasible.all() or any(g[k].nunique() != 1 for k in
                    ["cost_basis", "route_cap_yuan", "priority_keys", "policy", "safety_cap_ratio"]):
                raise ValueError("Unmatched programme constraints")
            params = dict(mode=mode, budget=budget)
            x, cap = main.loc[(mode, budget)], tight.loc[(mode, budget)]
            ref = max(GREEDY, key=lambda k: (g.at[k, SCORE], -g.at[k, "total_cost_yuan"]))
            base = g.loc[ref]
            if (ref != cap.reference_strategy or cap.total_cost_yuan > base.total_cost_yuan+eps
                    or cap.priority_keys != x.priority_keys or x.selected_keys != g.at[OPT, "selected_keys"]):
                raise ValueError("Misbound greedy cap")
            np.testing.assert_allclose([cap.greedy_score, cap.greedy_spend_yuan, x.best_greedy_score],
                                       [base[SCORE], base.total_cost_yuan, base[SCORE]], rtol=0, atol=eps)
            fixed = tuple(index[tuple(k)] for k in json.loads(x.priority_keys))
            for method, row in g.iterrows():
                selected = [index[tuple(k)] for k in json.loads(row.selected_keys)]
                plan = model._plan(selected, budget, row.route_cap_yuan, row.mip_gap)
                if not set(fixed) <= plan.chosen:
                    raise ValueError("Missing mandatory work")
                np.testing.assert_allclose([model.value(plan), plan.spend, len(plan.starts)],
                                           [row[SCORE], row.total_cost_yuan, row.n_sections], rtol=0, atol=eps)
                if method == OPT:
                    continue
                for metric in [SCORE, "total_cost_yuan", AREA, RISK, "n_sections"]:
                    suite.add("D1", metric, "same_budget", OPT, x[metric], paths, matched,
                              reference=method, before=row[metric], **params)
                key = fixed, plan.spend, min(plan.spend, row.route_cap_yuan)
                if key not in cache:
                    cache[key] = strict_program(model, plan.spend, fixed, row.route_cap_yuan)
                exact = cache[key]
                score = model.value(exact)
                if score+eps < model.value(plan):
                    raise ValueError("Feasible reference exceeds exact optimum")
                suite.add("D1", SCORE, "strict_equal_spend", OPT, score, paths, strict,
                          reference=method, before=model.value(plan), **params)
                suite.add("D1", "total_cost_yuan", "strict_equal_spend", OPT, exact.spend, paths, strict,
                          reference=method, before=plan.spend, **params)
                selected_keys = model.selected(exact)[KEYS].to_numpy().tolist()
                certs.append(dict(gap_mode=mode, budget_yuan=budget, reference=method, best_greedy=method == ref,
                    reference_spend_yuan=plan.spend, actual_spend_yuan=exact.spend, reference_score=model.value(plan),
                    score=score, mip_gap=exact.gap, selected_keys=json.dumps(selected_keys, separators=(",", ":")),
                    source_artifact=" | ".join(map(relative, paths)), method_note=strict))
            suite.add("D1", "total_cost_yuan", "greedy_spend_cap", OPT, cap.total_cost_yuan, paths,
                      "冻结的上限复算允许节余，费用包含进场。负差值表示未花完对照账单。",
                      reference=ref, before=base.total_cost_yuan, **params)
            for name, score, detail in [
                    ("same_budget_best", x[SCORE], matched),
                    ("greedy_spend_cap", cap[SCORE], "上限收紧到较优贪心账单，允许少花。"),
                    ("strict_best", next(r["score"] for r in certs[-len(GREEDY)-1:] if r["best_greedy"]), strict)]:
                suite.add("D1", SCORE, name, OPT, score, paths, detail,
                          reference=ref, before=base[SCORE], **params)
            if budget not in legacy.index:
                # The current constraint grid also includes budgets never run by the frozen v2 study.
                continue
            old = legacy.loc[budget]
            for metric in ["isolated_100m", "non_exempt_isolated_100m", *sorted(k for k in x.index if k.startswith("share_"))]:
                suite.add("D1", metric, "frozen_discrete", OPT, x[metric], [FRONT, *historical_source],
                          "冻结 v2 的离散稳健解。孤立按实际百米且同车道两侧未入选。工法份额按入选单元计，含过渡。"
                          "两版成本与可行域不同。", reference=suite.cfg["historical_strategy"], before=old[metric], **params)
    pd.DataFrame(certs).to_csv(out/"strict_equal_spend_certificates.csv", index=False, lineterminator="\n")
    for stratum in ["same_budget_best", "greedy_spend_cap", "strict_best"]:
        diffs = np.array([r["delta"] for r in suite.rows if r["stratum"] == stratum and r["metric"] == SCORE])
        for k, mask in [("wins", diffs > eps), ("ties", abs(diffs) <= eps), ("losses", diffs < -eps)]:
            suite.add("D1", k, stratum, OPT, int(mask.sum()), paths,
                      f"逐档对两种贪心中得分较高者统计，绝对差不超过 {eps:g} 记平。", n=len(diffs))
    grid = C/"epsilon_pareto_grid.csv"
    points = pd.read_csv(grid)
    for mode, rows in points.groupby("gap_mode"):
        feasible = rows[rows.feasible]
        nd = feasible[feasible.nondominated_on_grid].drop_duplicates(
            ["budget_yuan", RISK, AREA, "evid_urgency_m2"])
        for k, v in [("epsilon_feasible", len(feasible)), ("epsilon_distinct_nondominated", len(nd))]:
            suite.add("D1", k, "epsilon_grid", OPT, v, [grid], "逐模式逐预算按三轴目标去重。仅限离散 ε 网格。", n=len(rows), mode=mode)


def gini(values):
    x = np.asarray(values, float)
    if not np.isfinite(x).all() or np.any(x < 0) or x.sum() <= 0:
        raise ValueError("Undefined Gini")
    return np.abs(x[:, None]-x).sum()/(2*len(x)*x.sum())


def route_spend(row, options, routes):
    keys = pd.MultiIndex.from_tuples([tuple(pair) for pair in json.loads(row.selected_keys)], names=KEYS)
    d = options.loc[keys].reset_index()
    if not d.segment_id.is_unique:
        raise ValueError("Repeated project unit")
    selected = set(keys)
    start = np.array([(p, m) not in selected for p, m in zip(d.predecessor_id, d.treatment_id)])
    amounts = d.var_cost_yuan + d.setup_yuan*start
    spend = amounts.groupby(d.route_id).sum().reindex(routes, fill_value=0.)
    np.testing.assert_allclose([spend.sum(), spend.max(), start.sum()],
                               [row.total_cost_yuan, row.max_route_spend_yuan, row.n_sections], rtol=0, atol=1e-5)
    return spend


def _policy(suite, cfg):
    path = C/"safety_policy_sensitivity.csv"
    safety = pd.read_csv(path)
    ledger = C/"ledgers/02_safety_preemption_ledger.csv"
    audits = pd.read_csv(ledger)
    settings = cfg["safety"]
    for (mode, budget), frame in safety.groupby(["gap_mode", "budget_yuan"]):
        free = frame[frame.policy.eq(settings["ablation"])].squeeze()
        for _, row in frame[frame.policy.eq(settings["primary"])].iterrows():
            note = ("JTG/T 5310—2026 §6.3.1 的研究情景，优先额限定第一阶段承诺。"
                    "安全代价为 1−优先净效益/自由竞争净效益。复核信号未确认为隐患。")
            context = dict(mode=mode, budget=budget)
            stratum = f"safety_reserve_{row.safety_cap_ratio:g}"
            files = [path, C/"standard_anchors.json", CFG]
            suite.add("D2", "price_of_safety", stratum, row.policy, 1-row[SCORE]/free[SCORE], files,
                      note, unit="fraction", **context)
            for metric in ["safety_covered", SCORE]:
                suite.add("D2", metric, stratum, row.policy, row[metric], files, note,
                          reference=free.policy, before=free[metric], **context)
    for name, group in [("all_signals", audits), ("feasible_skid_windows", audits[audits.has_sectional_skid_option])]:
        suite.add("D2", "safety_coverage", name, settings["primary"], group.covered.mean(), [ledger],
                  "展示档实际覆盖数除以本组安全复核单元，另列具备可行连续抗滑窗口的子集。", n=len(group),
                  mode=cfg["ledger_gap_mode"], budget=cfg["ledger_budget_yuan"])
    sensitivity = C/"scenario_sensitivity.csv"
    table = pd.read_csv(sensitivity)
    network = pd.read_csv(CANDIDATES)
    routes = sorted(network.route_id.unique())
    options = unique_index(pd.read_parquet(OPTIONS), KEYS)
    pending = C/"pending_field_reinspection_queue.csv"
    queue = pd.read_csv(pending)
    source = ROOT/cfg["local"]["h1"]/"units.jsonl"
    spec = cfg["anomaly"]
    with source.open() as f:
        blocked = [r for r in map(json.loads, f) if r["status"] == "quality_blocked"]
    blocks = {spec["block_template"].format(route_id=r["route_id"], block=int(r["start_stake_m"]//spec["block_width_m"]))
              for r in blocked}
    mask = network.candidate & network.spatial_block_id.isin(blocks)
    if set(network.loc[mask, "segment_id"]) != set(queue.segment_id):
        raise ValueError("Anomaly-block queue differs from H1")
    for route, n in pd.Series([r["route_id"] for r in blocked]).value_counts().items():
        suite.add("D2", "blocked_by_route", route, "Scenario-Block-Clean", n, [source, CFG],
                  "按 H1 质量隔离标志统计原有异常观测，保留路线 ID，不重复计入待复测候选。")
    for k, v in dict(blocked_observations=len(blocked), anomaly_blocks=len(blocks),
                     pending_candidates=len(queue), pending_blocks=queue.spatial_block_id.nunique()).items():
        suite.add("D2", k, "block_clean", "Scenario-Block-Clean", v, [pending, CANDIDATES, source, CFG],
                  "按来源路线与起点公里块复核。全部异常块与其中含候选的块分别计数。")
    for mode, data in table.groupby("gap_mode"):
        base = data[(data.group == "route_cap") & data.setting.eq("1.0")].squeeze()
        raw = route_spend(base, options, routes)
        evidence = data[data.group.eq("evidence")]
        for threshold, rows in evidence.groupby("bel_eff_threshold"):
            pair = unique_index(rows, "setting")
            for metric in ("input_options", "n_candidates", SCORE):
                suite.add("D2", metric, f"evidence_{threshold:g}", "eligible_regions",
                          pair.at["eligible_regions", metric], [sensitivity, CFG, OPTIONS],
                          "相同支持度阈值下，比较纳入建议偏离及需先行处治的四区方案和严格两区方案。",
                          reference="strict_pos_regions", before=pair.at["strict_pos_regions", metric],
                          mode=mode, budget=cfg["ledger_budget_yuan"])
        recovery = unique_index(data[data.group.eq("recovery_ci")], "setting")
        for bound in ("lo", "hi"):
            for metric in (SCORE, "total_cost_yuan", "n_candidates"):
                suite.add("D2", metric, "recovery_ci", bound, recovery.at[bound, metric],
                          [sensitivity, CFG, ROOT/"configs/decision_v3/treatment_lcca_catalog.yaml"],
                          "同时替换微表处代理及 HET-P 的恢复率区间端点，再优化。属于参数敏感性。",
                          reference="central", before=base[metric], mode=mode, budget=cfg["ledger_budget_yuan"])
        for _, row in data.iterrows():
            if row.group == "network" and row.setting.startswith(suite.cfg["boundary"]+"/"):
                setting = row.setting.split("/")[1]
                label = "anomaly"
            elif row.group == "route_cap":
                setting = "cap_"+row.setting
                label = "equity"
            else:
                continue
            spend = route_spend(row, options, routes)
            paths = [sensitivity, OPTIONS, CANDIDATES, pending, CFG]
            note = ("同一全路线集合含零支出。按同工法前驱重建进场费，份额分母为实际总支出。"
                    "相对不限额全样本，限额按预算上限计算，异常隔离后重排。")
            common = dict(reference="uncapped_full", budget=row.budget_yuan, mode=mode)
            for metric, before, value in [("route_gini", gini(raw), gini(spend)),
                    ("total_cost_yuan", raw.sum(), spend.sum()), (SCORE, base[SCORE], row[SCORE]),
                    ("n_candidates", base.n_candidates, row.n_candidates)]:
                suite.add("D2", metric, label, setting, value, paths, note, before=before, **common)
            if label == "anomaly":
                suite.add("D2", "pool_size", label, setting, row.n_pool, paths, note, budget=row.budget_yuan, mode=mode)
            for route in routes:
                suite.add("D2", "route_share", route, setting, spend[route]/spend.sum(), paths, note,
                          before=raw[route]/raw.sum(), **common)


def _field_programme(suite, cfg):
    selected = C/"frontier_selected_options.parquet"
    work = C/"ledgers/04_field_testing_workorder.csv"
    safety = C/"ledgers/02_safety_preemption_ledger.csv"
    catalog = ROOT/"configs/decision_v3/treatment_lcca_catalog.yaml"
    mode, budget = cfg["ledger_gap_mode"], cfg["ledger_budget_yuan"]
    plan = pd.read_parquet(selected, filters=[("gap_mode", "=", mode), ("budget_yuan", "=", budget)])
    orders = pd.read_csv(work).dropna(subset=["package_id"])
    mandatory = orders[orders.workorder_tier.eq("selected_section_mandatory")]
    reserve = orders[orders.workorder_tier.eq("reserve_candidate_voi")]
    hir = plan[plan.treatment_id.eq(suite.cfg["hir"])]
    rap = mandatory[mandatory.package_id.eq("PKG_RAP_LAB")]
    if (orders.duplicated(["segment_id", "package_id"]).any() or orders.total_cost_yuan.isna().any()
            or orders.total_cost_yuan.sum() > cfg["voi_budget_yuan"] or len(orders) != len(mandatory)+len(reserve)
            or set(plan.segment_id) != set(mandatory.segment_id) or not mandatory.additional_l2_fields.eq("[]").all()
            or set(plan.segment_id) & set(reserve.segment_id) or set(hir.segment_id) != set(rap.segment_id)
            or hir.length_exempt.any() or hir.restores_skid.any()):
        raise ValueError("Unreconciled selected-section testing or HIR eligibility")
    sources = [work, selected, safety, CFG, catalog]
    def add(metric, value, group="selected_plan"):
        suite.add("D2", metric, group, OPT, value, sources,
                  "按入选方案逐单元核对过渡、就地热再生 RAP 和补测包。按路线和检测包去重进场，费用为情景试算。",
                  mode=mode, budget=budget)
    add("priced_methods", len(load_catalog()["treatments"]))
    add("plan_candidates", (~plan.is_transition).sum())
    add("plan_transitions", plan.is_transition.sum())
    add("plan_sections", plan.section_id.nunique())
    add("plan_spend", plan.var_cost_yuan.sum()+plan.charged_setup_yuan.sum())
    add("hir_rap_units", rap.segment_id.nunique())
    audit = pd.read_csv(safety)
    spots = audit.special_kind.isna() & ~audit.has_sectional_skid_option
    if not spots.equals(audit.status.eq("routine_spot_remediation")):
        raise ValueError("Isolated signals misrouted")
    add("spot_remediation_units", spots.sum())
    for tier, group in orders.groupby("workorder_tier"):
        add("test_packages", len(group), tier)
        add("test_spend", group.total_cost_yuan.sum(), tier)
        add("test_units", group.segment_id.nunique(), tier)


def _ranks(suite, cfg):
    source = C/"smaa_unit_rankings.csv"
    rankings = pd.read_csv(source)
    ranks, paths = {}, {}
    for regime, g in rankings.groupby("weight_regime"):
        suffix = "" if regime == cfg["primary_regime"] else "_"+regime
        paths[regime] = C/f"smaa_rank_acceptability_matrix{suffix}.parquet"
        matrix = pd.read_parquet(paths[regime]).sort_index()
        g = unique_index(g, "segment_id").loc[matrix.index]
        n = len(g)
        x = matrix[[f"rank_{r}" for r in range(1, n+1)]].to_numpy()
        if x.shape != (n, n) or np.any(x < 0):
            raise ValueError("Invalid rank matrix")
        for axis in [0, 1]:
            np.testing.assert_allclose(x.sum(axis), 1., atol=1e-10, rtol=0)
        entropy = entr(x).sum(1)
        # Integer Monte Carlo counts preserve exact ties for Kendall tau-b.
        counts = np.rint(x*cfg["smaa_samples"]).astype(np.int64)
        np.testing.assert_allclose(counts/cfg["smaa_samples"], x, rtol=0, atol=1e-12)
        ranks[regime] = pd.Series(counts @ np.arange(1, n+1)/cfg["smaa_samples"], index=matrix.index)
        np.testing.assert_allclose(ranks[regime], g.expected_rank, atol=1e-9)
        np.testing.assert_allclose(entropy, g.rank_entropy_nats, atol=1e-9)
        for name, value in zip(["mean", "p10", "median", "p90"], [entropy.mean(), *np.quantile(entropy, [.1, .5, .9])]):
            suite.add("D2", "rank_entropy_"+name, "full_pool", regime, value, [source, paths[regime], CFG],
                      "按完整秩矩阵逐单元计算 −Σ b log b，0 log 0 定为 0。", n=n, unit="nat")
    for left, right in combinations(ranks, 2):
        if not ranks[left].index.equals(ranks[right].index):
            raise ValueError("Different SMAA populations")
        tau = kendalltau(ranks[left], ranks[right], variant="b").statistic
        suite.add("D2", "kendall_tau_b", left, right, tau, [source, paths[left], paths[right], CFG],
                  "按单元 ID 对齐两组期望名次，Kendall τ-b 保留并列。共用抽样，仅描述秩相关。", n=len(ranks[left]))


def decisions(suite, out):
    cfg = load_config()
    _duels(suite, cfg, out)
    _policy(suite, cfg)
    _field_programme(suite, cfg)
    _ranks(suite, cfg)
    lane, start, end, old, selected = corridor(suite.cfg, cfg)
    for metric, value in dict(start_m=start, end_m=end, old_isolated=old.isolated.sum(),
            sections=selected.section_id.nunique(), length_m=selected.length_m.sum(),
            transition_m=selected.loc[selected.is_transition, "length_m"].sum()).items():
        suite.add("D1", "corridor_"+metric, "/".join(lane), OPT, value,
                  [LEGACY, D2/"pareto_budget_frontier.csv", HISTORICAL_OPTIONS, OPTIONS,
                   C/"frontier_selected_options.parquet", CFG],
                  "示例窗按旧解孤立数、与新解重叠数、最长连续段和入选长度依次最大化。仅示意，非随机样本。",
                  budget=cfg["ledger_budget_yuan"], mode=cfg["ledger_gap_mode"])


def corridor(settings, cfg):
    """Select a descriptive same-lane window, with ties broken by the ordered spatial key."""
    width = settings["corridor_window_m"]
    budget = cfg["ledger_budget_yuan"]
    old = historical(settings["historical_strategy"]).loc[budget]
    ids = dict(json.loads(old.selected_keys))
    units = pd.read_parquet(OPTIONS).drop_duplicates("segment_id").set_index("segment_id").loc[list(ids)].copy()
    units["isolated"] = ~units.predecessor_id.isin(ids) & ~units.successor_id.isin(ids) & units.length_m.eq(100)
    if units.isolated.sum() != old.isolated_100m:
        raise ValueError("Corridor isolation conflicts with historical register")
    selected = pd.read_parquet(C/"frontier_selected_options.parquet",
        filters=[("gap_mode", "=", cfg["ledger_gap_mode"]), ("budget_yuan", "=", budget)])
    keys = ["route_id", "direction", "lane"]
    best = None
    for identity, group in selected.groupby(keys):
        legacy = units[units[keys].eq(pd.Series(identity, index=keys)).all(axis=1)]
        for start in sorted(set(legacy.start_m) | set(group.start_m)):
            end = start+width
            prev = legacy[legacy.start_m.ge(start) & legacy.end_m.le(end)]
            now = group[group.start_m.ge(start) & group.end_m.le(end)]
            if now.empty or not prev.isolated.any():
                continue
            lengths = now.groupby("section_id").length_m.sum()
            linked = prev[prev.isolated].index.isin(now.segment_id).sum()
            score = (prev.isolated.sum(), linked, lengths.max(), now.length_m.sum())
            if best is None or score > best[0]:
                best = score, identity, start, end, prev, now
    if best is None:
        raise ValueError("No same-lane comparison containing an isolated historical choice")
    _, identity, start, end, old_rows, new_rows = best
    return identity, start, end, old_rows, new_rows
