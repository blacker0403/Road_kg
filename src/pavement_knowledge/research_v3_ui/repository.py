"""Read-only, network-independent projections of the three scientific releases."""
from functools import cached_property
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
import yaml

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v3.smaa_full_archive import RankArchive, run_smaa
from . import ROOT
from .evidence import Evidence, decode
from .ledgers import Ledgers

SID = "segment_id"
TID = "treatment_id"
LANE = ["route_id", "direction", "lane"]
LOCATION = [*LANE, "start_m", "end_m"]
ALIASES = {"direction_code": "direction", "lane_code": "lane", "start_stake_m": "start_m",
           "end_stake_m": "end_m", "structure_category": "structure"}
ARRAY_FIELDS = ("obstacles", "pretreatment_codes", "advisory_deviations", "advisory_gaps",
                "l2_missing", "min_verification_set")
SCENARIOS = ("Scenario-Full", "Scenario-Block-Clean")


def _yaml(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def settings(root=ROOT, config_path=None, config=None):
    """A small overlay can point at a portable release without repeating presentation defaults."""
    base = _yaml(ROOT / "configs/research_v3_ui/workbench.yaml")
    custom = _yaml(Path(root) / config_path) if config_path else {}
    custom = custom | (config or {})
    for k, v in custom.items():
        base[k] = base[k] | v if isinstance(base.get(k), dict) else v
    return base


def _records(frame):
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def _frame(path):
    ids = [SID, TID, *LANE, "detail_id", "source_record_id", "left_segment_id", "right_segment_id"]
    if path.suffix == ".parquet":
        frame = pd.read_parquet(path)
    else:
        frame = pd.read_csv(path, dtype=dict.fromkeys([*ids, "direction_code", "lane_code"], str),
                            keep_default_na=False, na_values=[""])
    frame = frame.rename(columns=ALIASES)
    for column in frame.columns.intersection(ids):
        if not pd.api.types.is_string_dtype(frame[column].dtype):
            frame[column] = frame[column].astype("string")
    return frame


def _forecast(row, prefix):
    points = sorted((int(k.rsplit("_q", 1)[1]) / 100, v) for k, v in row.items()
                    if re.fullmatch(prefix + r"_q\d+", k) and v is not None)
    if not points or (prefix == "pqi" and row.get("input_mode") == "pci_fallback"):
        return None
    p, values = zip(*points)
    if np.any(np.diff(values) < -1e-8) or min(values) < 0 or max(values) > 100 or max(p) > 1:
        raise ValueError("Invalid forecast quantiles")
    return dict(quantiles=dict(points), dots=np.interp((np.arange(20) + .5) / 20, p, values).tolist(),
                median=row.get(prefix + "_q50"), lo=row.get(prefix + "_conformal_lo"),
                hi=row.get(prefix + "_conformal_hi"), probability=row.get(prefix + "_prob_lt_threshold_cdf"))


def _merge_units(units, extra):
    """Never silently relocate or duplicate observations across releases."""
    if not extra[SID].is_unique:
        raise ValueError("Duplicate unit key")
    extra = extra.set_index(SID).reindex(units.index)
    shared = units.columns.intersection(extra.columns)
    for key in shared.intersection([*LOCATION, "highway_grade", "source_record_id", "detail_id",
                                    "as_of_year", "candidate", "pavement_type", "pci_standard_t", "spatial_block_id"]):
        conflict = extra[key].notna() & units[key].notna() & extra[key].ne(units[key])
        if conflict.any():
            raise ValueError(f"Conflicting {key} for {conflict.idxmax()}")
    for col in shared:
        if units[col].isna().any():
            units[col] = units[col].fillna(extra[col])
    return units.join(extra.drop(columns=shared))


class ResearchRepository:
    def __init__(self, root=ROOT, config_path=None, *, data_root=None, config=None):
        self.config = settings(root, config_path, config)
        self.data_root = (Path(root) / (data_root or self.config["data_root"] or ".")).resolve()
        self.paths = {k: self.data_root / v for k, v in self.config["paths"].items() if v}
        self.manifests, self._hashes, self._input_hashes = {}, {}, {}
        for phase in ("phase_a", "phase_b", "phase_c"):
            self._manifest(phase)
        self.c = self.paths["phase_c"]
        self.a = self.paths["phase_a"]
        for phase in ("phase_a", "phase_b"):
            self._verified(self.paths[phase] / "manifest.json")
        decision_path = self.paths.get("decision_config")
        self.decision = _yaml(self._verified(decision_path)) if decision_path and decision_path.is_file() else {}
        knowledge = _yaml(self._verified(self.paths["knowledge_config"]))
        standards = self.config.get("standards_root")
        standards_root = self.data_root / standards if standards else self.data_root
        if not standards and not (standards_root / knowledge["rules_path"]).is_file():
            standards_root = ROOT
        self._verified(standards_root / knowledge["rules_path"])
        anchors = json.loads(self._verified(self.c / "standard_anchors.json").read_text())
        self.evidence = Evidence(knowledge, standards_root, self.config["counterfactual"], anchors)
        self.ledgers = Ledgers(self.c / "ledgers", self.config["ledgers"], self._verified)
        self.matrix = self._read(self.a / "evidential_unit_matrix_v4_1.parquet")
        if self.matrix.duplicated([SID, TID]).any() or not set(self.matrix[TID]) <= self.evidence.engine.rules.keys():
            raise ValueError("Duplicate evidence key or missing verified treatment binding")
        self.matrix = self.matrix.set_index(SID).sort_index()
        self.workorders = self._read(self.a / "voi_workorder_preview.csv")
        self.voi_frontier = self._read(self.a / "combinatorial_voi_frontier.csv")
        self.ablation = self._read(self.a / "pcst_graph_ablation_v4_1.csv")
        self.coverage = self._read(self.paths["phase_b"] / "known_stratum_coverage.csv")
        self.lcca = self._read(self.c / "unit_treatment_lcca.parquet")
        self.selected = self._read(self.c / "frontier_selected_options.parquet")
        self.legacy = self._read(self.c / "frozen_v2_replay.csv")
        self.frontier = self._read(self.c / "pareto_budget_frontier.csv")
        self.sensitivity = self._read(self.c / "scenario_sensitivity.csv")
        self.safety = self._read(self.c / "safety_policy_sensitivity.csv")
        self.epsilon = self._read(self.c / "epsilon_pareto_grid.csv")
        self.duel = self._read(self.c / "matched_baseline_duel.csv")
        self.equal = self._read(self.c / "matched_spend_audit.csv")
        pending = self.c / "pending_field_reinspection_queue.csv"
        self.pending = set(self._read(pending)[SID]) if pending.exists() else set()
        self._load_network()
        self._load_ranks()
        self._load_plans()
        self.meta = self._metadata()

    def _manifest(self, phase):
        path = self.paths[phase] / "manifest.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as ex:
            raise ValueError(f"Missing or unreadable {phase} manifest") from ex
        if (not isinstance(doc, dict) or not doc or doc.get("drift")
                or not isinstance(doc.get("protected", {}), dict) or doc.get("protected", {}).get("drift")
                or not isinstance(doc.get("outputs_sha256", {}), dict)
                or str(doc.get("status", "ok")).lower() not in {"ok", "passed", "verified", "complete", "success"}
                or str(doc.get("phase", phase[-1])).lower() != phase[-1] or doc.get("passed") is False):
            raise ValueError(f"Invalid or failed {phase} manifest")
        self.manifests[phase] = dict(version=doc.get("version", doc.get("transform_version")),
                                     sha256=sha256(path), drift=[], status="ok")
        for records in (doc.get("inputs_sha256", {}), doc.get("protected", {}).get("inputs_sha256", {}),
                        doc.get("code_sha256", {})):
            if not isinstance(records, dict):
                raise ValueError(f"Invalid inputs in {phase} manifest")
            for name, digest in records.items():
                target = self.data_root / name
                if self._input_hashes.setdefault(target, digest) != digest:
                    raise ValueError(f"Conflicting release inputs: {name}")
        for name, digest in doc.get("outputs_sha256", {}).items():
            # Phase B hashes are root-relative. A and C use release-relative names.
            if phase == "phase_b":
                folder = "phase_b_data" if name.startswith("data/") else phase
                directory = self.paths[folder]
                target = (directory if directory.is_dir() else path.parent) / Path(name).name
            else:
                target = path.parent / name
            self._hashes[target] = digest

    def _verified(self, path):
        if not path.is_file():
            raise ValueError(f"Missing release file: {path.name}")
        digests = {m[path] for m in (self._hashes, self._input_hashes) if path in m}
        if digests and digests != {sha256(path)}:
            raise ValueError(f"Release hash mismatch: {path.name}")
        return path

    def _read(self, path):
        return _frame(self._verified(path))

    def _operational_input(self, key, name):
        folder = self.decision.get("local", {}).get(key)
        path = self.data_root / folder / name if folder else None
        if self.data_root == ROOT:
            if path not in self._input_hashes or not path.is_file():
                raise ValueError(f"Missing or unregistered local {key.upper()} input: {path or name}")
        elif path is None or not path.is_file():
            return None
        return self._verified(path)

    def _load_network(self):
        h1 = self._operational_input("h1", "units.jsonl")
        h2 = self._operational_input("h2", "assessments.jsonl")
        folder = self.paths["phase_b_data"]
        if not folder.is_dir():
            folder = self.paths["phase_b"]
        files = list(folder.glob("operational_*_v3_1.parquet"))
        if "forecast" in self.paths:
            files = [self.paths["forecast"]]
        if len(files) != 1:
            raise ValueError("Specify one operational forecast in paths.forecast")
        self.forecasts = self._read(files[0]).set_index(SID)
        if not self.forecasts.index.is_unique:
            raise ValueError("Duplicate operational forecast")
        env = self._read(self.paths.get("envelope", folder / "5yr_ipcw_envelope_v2_1.parquet"))
        for df in [self.forecasts, env]:
            if (df.as_of_year.isna().any()
                    or ("knowledge_kind" in df and not df.knowledge_kind.eq("model_prediction").fillna(False).all())
                    or ("trained_through" in df and not df.trained_through.le(df.as_of_year).fillna(False).all())
                    or ("advisory_only" in df and not df.advisory_only.eq(True).fillna(False).all())):
                raise ValueError("Invalid forecast provenance")
        if not self.forecasts.target_year.eq(self.forecasts.as_of_year + 1).fillna(False).all():
            raise ValueError("Inconsistent annual forecast year")
        if "scenario" in env:
            scenario = self.decision.get("ipcw_scenario") or next(iter(env.scenario), None)
            env = env[env.scenario == scenario]
        if env.empty or not (env.horizon.ge(1) & env.horizon.mod(1).eq(0)).fillna(False).all():
            raise ValueError("Missing IPCW scenario or invalid horizon")
        if "target_year" not in env:
            env = env.assign(target_year=env.as_of_year + env.horizon)
        if not env.target_year.eq(env.as_of_year + env.horizon).fillna(False).all():
            raise ValueError("Inconsistent IPCW forecast year")
        if not env[SID].isin(self.forecasts.index).all():
            raise ValueError("Unbound IPCW unit")
        for key in ("route_id", "as_of_year", "input_mode", "tau_crit"):
            if key in env and key in self.forecasts and not env[key].eq(env[SID].map(self.forecasts[key])).fillna(False).all():
                raise ValueError(f"Conflicting IPCW {key}")
        if env.duplicated([SID, "target_year"]).any():
            raise ValueError("Duplicate IPCW horizon")
        self.envelope = env.sort_values([SID, "target_year"]).set_index(SID)
        identity = [*LOCATION, "highway_grade", "pavement_type", "candidate", "candidate_state", "as_of_year",
                    "source_record_id", "detail_id", "screening_inputs", "structure", "safety_recheck"]
        identity = self.matrix[self.matrix.columns.intersection(identity)].drop_duplicates()
        if set(identity.index) != set(self.forecasts.index):
            raise ValueError("Phase A/B unit mismatch")
        self.units = _merge_units(self.forecasts.copy(), identity.reset_index())
        triage = self.a / "network_triage_queues_v4_1.csv"
        if triage in self._hashes:
            queues = self._read(triage)
            if set(queues[SID]) != set(self.units.index):
                raise ValueError("Unbound maintenance triage")
            self.units = _merge_units(self.units, queues[[SID, "candidate", "source_record_id",
                                                          "maintenance_triage", "full_5_inspection_required"]])
        candidates = self._read(self.c / "network_candidates.csv")
        if not set(candidates[SID]) <= set(self.units.index):
            raise ValueError("Unbound Phase C candidate")
        self.units = _merge_units(self.units, candidates)
        self.blocked = set(self.decision.get("anomaly", {}).get("additional_block_ids", []))
        self.sources = {}
        if h1:
            spec = self.decision["anomaly"]
            with h1.open(encoding="utf-8") as stream:
                for item in map(json.loads, stream):
                    if item["status"] == "quality_blocked":
                        self.blocked.add(spec["block_template"].format(route_id=item["route_id"],
                            block=int(item["start_stake_m"] // spec["block_width_m"])))
        if h2:
            with h2.open(encoding="utf-8") as stream:
                for item in map(json.loads, stream):
                    if item[SID] in self.units.index:
                        if item["source_record_id"] != self.units.at[item[SID], "source_record_id"]:
                            raise ValueError("Unbound observation source")
                        self.sources[item[SID]] = dict(
                            observed_facts=item["need"]["observed"], source_locator=item["source_locator"],
                            detail_locator=item["detail"].get("source_locator"),
                            safety_recheck="safety_recheck" in item["need"]["actions"])
            self.units.loc[list(self.sources), "safety_recheck"] = [r["safety_recheck"] for r in self.sources.values()]
        obs = self.paths.get("observations")
        if obs and obs.is_file():
            cols = [SID, *LOCATION, "source_record_id", "structure", "traffic_year", "pqi_t",
                    "natural_traffic_veh_per_day", "service_age_years", "pci_standard_t", "as_of_year"]
            frame = self._read(obs)
            self.units = _merge_units(self.units, frame[frame.columns.intersection(cols)])
        self.units = self.units.sort_values(LOCATION)
        if (self.units[LOCATION].isna().any(axis=None) or (self.units.end_m <= self.units.start_m).any()
                or (self.units.groupby(LANE).end_m.shift() - self.units.start_m > 1e-7).any()):
            raise ValueError("Missing or invalid lane geometry")
        self.units[LANE] = self.units[LANE].astype(str)
        for key in ["candidate", "safety_recheck"]:
            self.units[key] = self.units[key].eq(True).fillna(False)
        self.units["pending"] = self.units.index.isin(self.pending)
        self.structures = pd.DataFrame()
        if (path := self.paths.get("structures")) and path.is_file():
            self.structures = self._read(path)
        self.routes = {}
        if (path := self.paths.get("routes")) and path.is_file():
            self.routes = self._read(path).set_index("route_id").display_name.to_dict()

    def _load_ranks(self):
        ranks = self._read(self.c / "smaa_unit_rankings.csv")
        regimes = list(ranks.weight_regime.unique())
        self.primary = self.decision.get("primary_regime", regimes[0])
        matrices = {}
        for regime in regimes:
            stem = "smaa_rank_acceptability_matrix"
            path = self.c / f"{stem}_{regime}.parquet"
            if regime == self.primary and not path.exists():
                path = self.c / f"{stem}.parquet"
            m = self._read(path)
            if SID in m:
                m = m.set_index(SID)
            m.index = m.index.astype(str)
            ids = ranks.loc[ranks.weight_regime.eq(regime), SID]
            if (set(m.index) != set(ids) or not set(ids) <= set(self.units.index)
                    or m.shape != (len(ids), len(ids)) or not m.index.is_unique or (m < 0).any(axis=None)
                    or not all(np.allclose(m.to_numpy().sum(axis=axis), 1) for axis in (0, 1))):
                raise ValueError(f"Unbound or invalid rank probabilities: {regime}")
            matrices[regime] = m
        self.archive = RankArchive(ranks, matrices, self._read(self.c / "smaa_contested_pairs.csv"))

    @cached_property
    def clean_archive(self):
        # Use the same seed, traffic bounds and criteria as Phase C when inputs are available.
        u = self.units
        if (not self.pending or "weight_regimes" not in self.decision
                or not {"natural_traffic_veh_per_day", "service_age_years", "pqi_t", "spatial_block_id",
                        "pci_standard_prob_lt90_cdf"} <= set(u)):
            return None
        primary = self.archive.primary(self.decision)
        retained = primary.index.difference(self.pending)
        if retained.empty:
            return None
        mask = u.spatial_block_id.isin(self.blocked | set(u.loc[u.pending, "spatial_block_id"]))
        traffic = u.natural_traffic_veh_per_day.mask(mask)
        if "traffic_year" in u:
            traffic = traffic.where(u.traffic_year.le(u.as_of_year))
        pool = u.loc[retained].copy()
        pool["max_bel_eff"] = primary.max_bel_eff
        for name, agg in [("lo", "min"), ("hi", "max")]:
            bounds = traffic.groupby(u.route_id).agg(agg)
            pool["traffic_" + name] = traffic.fillna(u.route_id.map(bounds))
        pool["natural_traffic_veh_per_day"] = traffic
        return run_smaa(pool.reset_index(), self.decision)

    def _load_plans(self):
        self.plans = {}
        if self.frontier.duplicated(["gap_mode", "budget_yuan"]).any():
            raise ValueError("Ambiguous budget solution")
        for row in _records(self.frontier):
            if row.get("feasible", True):
                self.plans[row["gap_mode"], 1., row["budget_yuan"]] = row
        for row in _records(self.sensitivity[self.sensitivity.group.eq("route_cap")]):
            cap = float(row["setting"])
            if cap != 1 and row.get("feasible", True):
                self.plans[row["gap_mode"], cap, row["budget_yuan"]] = row
        if not self.plans:
            raise ValueError("No verified budget nodes")
        if self.selected.duplicated(["gap_mode", "budget_yuan", SID]).any():
            raise ValueError("Repeated selected unit in a budget solution")
        self.selections = {}
        for (mode, budget), frame in self.selected.groupby(["gap_mode", "budget_yuan"]):
            if (mode, 1., budget) not in self.plans:
                raise ValueError("Unverified section solution")
            base = self.plans[mode, 1., budget]
            rows = _records(frame[[SID, TID, "section_id", "is_transition"]])
            if not set(frame[SID]) <= set(self.units.index) or len(rows) != base["n_units"]:
                raise ValueError("Unbound or incomplete section solution")
            if "selected_keys" in base and set(map(tuple, decode(base["selected_keys"]))) != set(zip(frame[SID], frame[TID])):
                raise ValueError("Section selection does not match the frontier")
            self.selections[mode, 1., budget] = {r[SID]: r for r in rows}
        for key, base in self.plans.items():
            if key[1] != 1:
                self.selections[key] = self._cap_selection(base)
            choices = self.selections.setdefault(key, {})
            if (len(choices) != base["n_units"]
                    or len({r["section_id"] for r in choices.values()}) != base["n_sections"]
                    or sum(r["is_transition"] for r in choices.values()) != base["n_transitions"]
                    or base["total_cost_yuan"] > key[2] or base["max_route_spend_yuan"] > key[1]*key[2] + 1e-6):
                raise ValueError("Archived units, section counts or costs disagree with budget solution")
        self.legacy_choices = {}
        if not self.legacy.empty:
            strategy = self.config.get("legacy_strategy", self.legacy.strategy.iloc[0])
            for r in self.legacy[self.legacy.strategy.eq(strategy)].itertuples():
                chosen = dict(decode(r.selected_keys))
                self.legacy_choices[r.budget_yuan] = (strategy, chosen)

    def _plan(self, gap_mode, route_cap, budget_yuan):
        mode = gap_mode if gap_mode is not None else self.default_mode
        nodes = sorted(b for m, cap, b in self.plans if m == mode and cap == route_cap)
        if not nodes:
            raise ValueError("No verified plan for this gap mode and route cap")
        requested = self.config["display_budget_yuan"] if budget_yuan is None else budget_yuan
        if budget_yuan is None and requested not in nodes:
            requested = nodes[len(nodes) // 2]
        budget = min(nodes, key=lambda b: (abs(b - requested), b))
        return dict(gap_mode=mode, route_cap=route_cap, budget_yuan=budget, budget_grid_yuan=nodes,
                    requested_budget_yuan=requested, snapped=budget != requested)

    def _catalog(self):
        labels = {}
        if (path := self.paths.get("taxonomy")) and path.is_file():
            labels = {t["id"]: t["standard_name"] for t in _yaml(self._verified(path))["treatments"]}
        for tid, rules in self.evidence.engine.rules.items():
            for rule in rules:
                title = rule["raw_source_excerpt"].splitlines()[0]
                if title.startswith("表 ") and "适用的各等级" in title:
                    labels.setdefault(tid, title.partition("适用的各等级")[0].split()[-1])
        for frame in (self.matrix, self.lcca, self.selected):
            if "name" in frame:
                labels.update(frame[[TID, "name"]].dropna().drop_duplicates().set_index(TID).name)
        for tid, spec in self.evidence.engine.catalog.items():
            if name := spec.get("label") or spec.get("name"):
                labels[tid] = name
        palette = self.config["palette"]["treatments"]
        ids = dict.fromkeys([*self.selected[TID].unique(), *self.lcca[TID].unique(), *self.matrix[TID].unique()])
        return [dict(treatment_id=t, label=labels.get(t, t), color=palette[i % len(palette)])
                for i, t in enumerate(ids)]

    def _metadata(self):
        def extent(df):
            return dict(start_m=float(df.start_m.min()), end_m=float(df.end_m.max()), unit_count=len(df))

        routes = []
        for route, df in self.units.groupby("route_id"):
            lanes = [dict(direction=d, lane=l, **extent(part))
                     for (d, l), part in df.groupby(["direction", "lane"])]
            routes.append(dict(route_id=route, label=self.routes.get(route, route), **extent(df),
                               highway_grades=sorted(df.highway_grade.unique()),
                               directions=sorted(df.direction.unique()), lanes=lanes))
        modes = list(dict.fromkeys(m for m, _, _ in self.plans))
        self.default_mode = self.decision.get("ledger_gap_mode", modes[0])
        if self.default_mode not in modes:
            self.default_mode = modes[0]
        default = self._plan(None, 1., None)
        # Choose a real, informative lane, with the most selected units in the display solution.
        choices = self.selections.get((self.default_mode, 1., default["budget_yuan"]), {})
        selected = self.units.loc[self.units.index.isin(choices)]
        best = (selected if len(selected) else self.units).groupby(LANE).size().idxmax()
        packages = [dict(package_id=pid, label=spec.get("label") or spec.get("name") or
                         spec["method_ref"].partition("，")[2].partition("，")[0] or pid,
                         **{k: spec[k] for k in ("fields", "unit_cost_yuan", "mobilisation_cost_yuan", "method_ref")})
                    for pid, spec in self.evidence.packages.items()]
        nodes = [dict(gap_mode=mode, route_cap=cap, budget_yuan=b) for mode, cap, b in sorted(self.plans)]
        return dict(routes=routes, unit_count=len(self.units), candidate_count=int(self.units.candidate.sum()),
                    highway_grades=sorted(self.units.highway_grade.unique()), default_lane=dict(zip(LANE, best)),
                    as_of_years=sorted(map(int, self.units.as_of_year.unique())),
                    target_years=sorted(map(int, self.units.target_year.unique())),
                    gap_modes=modes, default_gap_mode=self.default_mode, plan_nodes=nodes,
                    budget_grid_yuan=sorted({b for _, _, b in self.plans}),
                    default_budget_yuan=default["budget_yuan"], route_equity_caps=sorted({c for _, c, _ in self.plans}),
                    ledger_budget_yuan=self.decision.get("ledger_budget_yuan"),
                    ledger_gap_mode=self.decision.get("ledger_gap_mode"),
                    treatment_catalog=self._catalog(), test_packages=packages,
                    weight_regimes=list(self.archive.matrices), default_weight_regime=self.primary,
                    scenarios=list(SCENARIOS), ranking_count=len(self.archive.matrices[self.primary]),
                    candidate_top_k=int(self.archive.rankings.top_k.iloc[0]),
                    scope=self.decision.get("metadata", {}), palette=self.config["palette"])

    def network_meta(self):
        return self.meta

    def _cap_selection(self, plan):
        # Cap sensitivity publishes the selected keys only. Reconstruct contiguous
        # runs by the same lane, exact adjacency and method, without inventing work orders.
        keys = decode(plan["selected_keys"])
        if not keys:
            return {}
        methods = dict(keys)
        if not set(methods) <= set(self.units.index):
            raise ValueError("Unbound unit in route-cap sensitivity")
        units = self.units.loc[list(methods)].sort_values(LOCATION)
        out, run, prev = {}, 0, None
        for sid, row in units.iterrows():
            lane = tuple(row[LANE])
            if (lane, row.start_m, methods[sid]) != prev:
                run += 1
            out[sid] = dict(treatment_id=methods[sid], section_id=f"R{run:04d}", is_transition=not row.candidate)
            prev = lane, row.end_m, methods[sid]
        return out

    def strip_map(self, route_id, direction=None, lane=None, budget_yuan=None, gap_mode=None, route_cap=1.):
        plan = self._plan(gap_mode, route_cap, budget_yuan)
        key = plan["gap_mode"], route_cap, plan["budget_yuan"]
        selected = self.selections[key]
        strategy, legacy = self.legacy_choices.get(plan["budget_yuan"], (None, {}))
        frame = self.units[self.units.route_id.eq(route_id)]
        for column, value in (("direction", direction), ("lane", lane)):
            if value is not None:
                frame = frame[frame[column].eq(value)]
        if frame.empty:
            raise KeyError("Unknown route, direction or lane")
        cols = [*LOCATION, "safety_recheck", "maintenance_triage", "engineering_role", "ood_warning_level", "candidate", "structure", "special_kind",
                "highway_grade", "pci_standard_t", "input_mode", "pending", "predecessor_id", "successor_id"]
        rows = _records(frame[frame.columns.intersection(cols)].reset_index())
        for row in rows:
            sid = row[SID]
            choice = selected.get(sid, {})
            neighbours = (row.pop("predecessor_id", None), row.pop("successor_id", None))
            row.update(legacy_treatment_id=legacy.get(sid), legacy_isolated_100m=bool(
                sid in legacy and abs(row["end_m"] - row["start_m"] - 100) < 1e-6
                and not any(n in legacy for n in neighbours)),
                treatment_id=choice.get(TID), section_id=choice.get("section_id"),
                is_transition=choice.get("is_transition", False))
        structures = []
        if not self.structures.empty:
            s = self.structures
            s = s[s.route_id.eq(route_id) & s.direction.isin(frame.direction)
                  & s.end_m.gt(frame.start_m.min()) & s.start_m.lt(frame.end_m.max())]
            if "lane" in s:
                s = s[s.lane.isin(frame.lane)]
            structures = _records(s[s.columns.intersection([*LOCATION, "structure", "structure_id",
                                                            "bridge_tunnel_name", "source_record_id"])])
        return dict(**plan, route_id=route_id, direction=direction, lane=lane, units=rows, structures=structures,
                    legacy_strategy=strategy, section_source="archive" if route_cap == 1 else "derived_contiguous_runs",
                    start_m=float(frame.start_m.min()), end_m=float(frame.end_m.max()))

    def _evidence_rows(self, sid):
        if sid not in self.units.index:
            raise KeyError("Unknown segment")
        data = self.matrix.loc[[sid]]
        facts = decode(data.screening_inputs.iloc[0])
        keys = [TID, "region", "Bel_hard", "Pl_hard", "U_hard", "S_adv", "Bel_eff", "l2_verified", *ARRAY_FIELDS]
        rows = _records(data[data.columns.intersection(keys)])
        for row in rows:
            for k in ARRAY_FIELDS:
                row[k] = decode(row.get(k) or [])
        return facts, rows

    def unit(self, sid):
        facts, rows = self._evidence_rows(sid)
        record = _records(self.units.loc[[sid]])[0]
        place = {k: record.get(k) for k in [*LOCATION, "highway_grade", "pavement_type", "source_record_id",
                                            "detail_id", "area_source", "structure", "special_kind", "candidate",
                                            "safety_recheck", "pending", "spatial_block_id", "maintenance_triage",
                                            "full_5_inspection_required"]}
        prediction = {k: record.get(k) for k in ["as_of_year", "target_year", "trained_through", "input_mode",
                       "tau_crit", "calibration", "pqi_copula", "ood_warning_level", "ood_distance",
                       "route_mode_hist_support", "model", "pqi_risk_status", "engineering_role"]}
        prediction.update(knowledge_kind="model_prediction", advisory_only=True,
                          pci_standard=_forecast(record, "pci_standard"), pqi=_forecast(record, "pqi"),
                          dot_method="midpoint_quantiles_linear_interpolation_clamped_tails")
        keys = ["target_year", "horizon", "scenario", "pci_stabilized_ipcw", "pci_min", "pci_max",
                "risk_stabilized_ipcw", "risk_min", "risk_max"]
        prediction["trajectory"] = (_records(self.envelope.loc[[sid], self.envelope.columns.intersection(keys)])
                                    if sid in self.envelope.index else [])
        coverage = self.coverage
        prediction["coverage"] = _records(coverage[coverage.stratum.eq(record["input_mode"]) &
                                                    coverage.indicator.isin(["pci_standard", "pqi", "joint_5"])])
        lcca = self.lcca[self.lcca[SID].eq(sid)]
        orders = self.workorders[self.workorders[SID].eq(sid)]
        return dict(segment_id=sid, **place, prediction=prediction, treatments=rows,
                    provenance=self.evidence.provenance(rows, facts, place) | self.sources.get(sid, {}),
                    lcca=_records(lcca[lcca.columns.intersection([TID, "price_ref", "price_proxy", "cost_basis",
                                      "lcca_pvc_yuan", "lcca_euac_yuan", "var_cost_yuan", "min_length_m"])]),
                    voi_workorders=_records(orders[orders.columns.intersection(["budget_yuan", "method", "package_id"])]))

    def counterfactual_voi(self, segment_id, selected_packages, assume_pass):
        facts, rows = self._evidence_rows(segment_id)
        return self.evidence.simulate(segment_id, facts, [row[TID] for row in rows], selected_packages, assume_pass)

    def smaa_matrix(self, weight_regime=None, scenario=SCENARIOS[0], route_id=None, top_k=None):
        regime = weight_regime or self.primary
        if scenario not in SCENARIOS or regime not in self.archive.matrices:
            raise ValueError("Unknown ranking scenario or weight regime")
        if route_id is not None and route_id not in set(self.units.route_id):
            raise KeyError("Unknown route")
        clean = scenario == SCENARIOS[1]
        reranked = self.clean_archive if clean else None
        archive = reranked or self.archive
        matrix = archive.matrices[regime]
        ranks = archive.rankings[archive.rankings.weight_regime.eq(regime)].copy()
        ranks = ranks.join(self.units[[*LOCATION, "pending"]], on=SID)
        if clean:
            ranks = ranks[~ranks.pending]
        if route_id is not None:
            ranks = ranks[ranks.route_id.eq(route_id)]
        rows = _records(ranks.sort_values(["expected_rank", SID]).head(top_k or len(ranks)))
        for row in rows:
            row["central_weights"] = {k.removeprefix("central_weight_"): row.pop(k)
                                      for k in list(row) if k.startswith("central_weight_")}
            row["top_k_weights"] = {k.removeprefix("top_k_weight_"): row.pop(k)
                                    for k in list(row) if k.startswith("top_k_weight_")}
        ids = [r[SID] for r in rows]
        pairs = archive.pairs
        visible = pairs.weight_regime.eq(regime) & pairs.left_segment_id.isin(ids) & pairs.right_segment_id.isin(ids)
        basis = "recomputed_block_clean" if reranked else ("filtered_full_ranks" if clean else "archived_full")
        return dict(weight_regime=regime, scenario=scenario, route_id=route_id, basis=basis,
                    rank_count=matrix.shape[1], pool_count=len(ranks), rows=rows,
                    matrix=matrix.loc[ids].to_numpy().tolist(), contested_pair_count=int(visible.sum()),
                    contested_pairs=_records(pairs[visible].head(10)))

    def pareto_frontier(self, gap_mode=None, route_cap=1., budget_yuan=None):
        plan = self._plan(gap_mode, route_cap, budget_yuan)
        mode, budget = plan["gap_mode"], plan["budget_yuan"]

        def project(r):
            return {k: v for k, v in r.items() if k not in {"selected_keys", "priority_keys"}
                    and not k.startswith("share_")}

        def matching(frame):
            if route_cap != 1:
                return []
            return [project(r) for r in _records(frame[frame.gap_mode.eq(mode) & frame.budget_yuan.eq(budget)])]

        selected = self.plans[mode, route_cap, budget]
        shares = {k.removeprefix("share_"): v for k, v in selected.items() if k.startswith("share_") and v}
        points = [project(self.plans[mode, route_cap, b]) for b in plan["budget_grid_yuan"]]
        return dict(**plan, frontier=points, selected=project(selected), treatment_shares=shares,
                    epsilon=matching(self.epsilon), matched_duel=matching(self.duel),
                    equal_spend=next(iter(matching(self.equal)), None), safety=matching(self.safety),
                    sensitivity=matching(self.sensitivity), voi_frontier=_records(self.voi_frontier))
