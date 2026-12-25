"""Conditional empirical rank copulas for the full five-index asphalt profile."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import winkler_score
from pavement_knowledge.prediction_v3_1 import CFG as V31, PCI, SUBINDICES, require_history
from pavement_knowledge.prediction_v3_1.copula_joint_pqi import empirical_crps, rank_correlation
from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import probability_losses
from pavement_knowledge.prediction_v3_1.integrity import write_json
from pavement_knowledge.prediction_v3_1.panel_adapter import WEIGHTS, feature_columns, split_history
from pavement_knowledge.prediction_v3_1.three_state_tail_model import ZeroInflatedThreeStateModel
from pavement_knowledge.thesis_evaluation_v3.ablation_stats import BlockSample

from . import CFG, META, ROOT
from .annual_model_v3_3 import CUTOFF, PRIMARY, STAGES, _cohort, _validate_inputs
from .engineering_metrics import GRADE_SOURCE, MATRIX, WINDOW_SOURCE
from .feature_enrichment import load_panel

FAMILIES = ("independent", "global_gaussian", "regime_gaussian", "regime_student_t", "comonotonic")
ACTIVE = (PCI, "rqi", "rdi", "sri")
# JTG 5210-2018 Table 4.0.2 note 1 overrides PCI only. Also retain the v3.1 90-point comparison.
THRESHOLDS = {"joint": (92., 90., 90., 90.), "joint_v31": (V31["critical_thresholds"]["expressway"], 90., 90., 90.)}
TARGETS = [f"target_{i}_t1" for i in SUBINDICES]
PQI_METRICS = ("crps", "coverage", "width", "winkler")


def regimes(rows):
    """Only measured pre-forecast distress, excluding patch traces. Unknowns use the pooled law."""
    flags = rows[["has_non_patch_distress", "has_alligator_crack"]].to_numpy(float, na_value=np.nan)
    pci = rows.pci_standard_t.to_numpy(float)
    return np.select([(pci < 100) | (flags == 1).any(axis=1), (pci == 100) & (flags == 0).all(axis=1)],
                     ["damaged", "intact"], default="unknown")


def _events(values):
    """Vectorize all four expressway rows of Table 5.3.2-1 on complete observations or draws."""
    x = {k: values[i] for k, i in zip(("pci", "rqi", "rdi", "sri"), ACTIVE)}
    window = np.zeros_like(x["pci"], dtype=bool)
    for branch in MATRIX:
        match = np.ones_like(window)
        for key, limits in branch.items():
            if key == "skid_lt":
                match &= x["sri"] < limits
            else:
                match &= x[key] >= limits[0]
                if len(limits) == 2:
                    match &= x[key] < limits[1]
        window |= match
    result = {name: np.logical_or.reduce([values[i] < t for i, t in zip(ACTIVE, tau)])
              for name, tau in THRESHOLDS.items()}
    return dict(**result, window=window)


def _check_margins(rows, margins):
    if not rows.index.is_unique or any(
        not np.array_equal(margins[i].base, rows[i+"_t"].to_numpy(float), equal_nan=True) for i in SUBINDICES
    ):
        raise ValueError("Misaligned rows or marginal baselines")


@dataclass
class RegimeCopula:
    samples: int = V31["copula"]["samples"]
    seed: int = CFG["seed"]
    df: float = V31["copula"]["student_t_df"]

    def fit(self, prob, margins, *, cutoff):
        require_history(prob, cutoff, partition="prob")
        _check_margins(prob, margins)
        if (self.samples <= 0 or self.samples % 2 or self.df <= 0 or prob.panel_row_id.duplicated().any()):
            raise ValueError("Need unique prob rows, positive df and an even antithetic sample size")
        pit = np.column_stack([margins[i].cdf(prob[f"target_{i}_t1"].to_numpy(float), mid=True)
                               for i in SUBINDICES])
        ok = (prob.input_mode.eq("full_5").to_numpy() & prob[TARGETS].notna().all(axis=1).to_numpy()
              & np.isfinite(pit).all(axis=1))
        if not ok.any():
            raise ValueError("No complete prob-block observations")
        labels = regimes(prob)
        self.cutoff, self.corr, self.diagnostics = cutoff, {}, {}
        for name in ("global", "intact", "damaged"):
            use = ok if name == "global" else ok & (labels == name)
            corr, shrinkage = rank_correlation(pit[use])
            pooled = name != "global" and use.sum() < 3
            self.corr[name] = self.corr["global"] if pooled else corr
            self.diagnostics[name] = dict(n=int(use.sum()), pooled=pooled, shrinkage=None if pooled else shrinkage,
                                          correlation=self.corr[name].tolist())
        return self

    def ranks(self, family, regime):
        """Common innovations and rank-reordered antithetic grid keep all finite marginals identical."""
        if family not in FAMILIES or regime not in {"intact", "damaged", "unknown"}:
            raise ValueError("Unknown copula family or regime")
        rng = np.random.default_rng(self.seed)
        z = rng.standard_normal((self.samples//2, len(SUBINDICES)))
        if family == "comonotonic":
            z = np.repeat(z[:, :1], len(SUBINDICES), axis=1)
        elif family != "independent":
            name = "global" if family == "global_gaussian" or regime == "unknown" else regime
            z = z @ np.linalg.cholesky(self.corr[name]).T
            if family == "regime_student_t":
                z /= np.sqrt(rng.chisquare(self.df, (len(z), 1)) / self.df)
        # Both Gaussian and Student t CDFs are monotone, so ranks need no CDF evaluation.
        return np.argsort(np.argsort(np.vstack([z, -z]), axis=0), axis=0)

    def ensembles(self, rows, margins, *, batch=128):
        """Yield (indices, family, PQI ensemble, event probabilities) using only origin covariates."""
        _check_margins(rows, margins)
        if rows.as_of_year.lt(self.cutoff).any():
            raise ValueError("Forecast precedes copula calibration")
        labels = regimes(rows)
        weights = rows[WEIGHTS].to_numpy(float)
        grid = (np.arange(self.samples)+.5)/self.samples
        for regime in np.unique(labels):
            ids = np.flatnonzero((labels == regime) & rows.input_mode.eq("full_5").to_numpy())
            permutations = {family: self.ranks(family, regime) for family in FAMILIES}
            for start in range(0, len(ids), batch):
                idx = ids[start:start+batch]
                base = {i: margins[i].draws(idx, grid) for i in SUBINDICES}
                for family, order in permutations.items():
                    draws = {i: base[i][:, order[:, j]] for j, i in enumerate(SUBINDICES)}
                    pqi = sum(draws[i]*weights[idx, j, None] for j, i in enumerate(SUBINDICES))
                    risk = {key: event.mean(axis=1) for key, event in _events(draws).items()}
                    yield idx, family, pqi, risk


def score_ensembles(rows, margins, copula):
    """Score only observed full-five outcomes. Existing window members are outside the entry risk set."""
    keep = rows.input_mode.eq("full_5") & rows[TARGETS+["target_pqi_t1"]].notna().all(axis=1)
    observed = _events({i: rows[f"target_{i}_t1"].to_numpy(float) for i in ACTIVE})
    outside = ~_events({i: rows[i+"_t"].to_numpy(float) for i in ACTIVE})["window"]
    labels, frames = regimes(rows), []
    query = rows[feature_columns(rows.columns)]
    for idx, family, draws, probs in copula.ensembles(query, margins):
        valid = keep.to_numpy()[idx]
        idx, draws = idx[valid], draws[valid]
        if not len(idx):
            continue
        y = rows.target_pqi_t1.to_numpy(float)[idx]
        lo, hi = np.quantile(draws, [.1, .9], axis=1)
        frame = rows.iloc[idx][["panel_row_id", "segment_id", "spatial_block_id", "as_of_year"]].assign(
            family=family, regime=labels[idx], pqi_q10=lo, pqi_q90=hi, coverage=(y >= lo) & (y <= hi),
            width=hi-lo, winkler=winkler_score(y, lo, hi), crps=empirical_crps(draws, y),
            trained_through=copula.cutoff, target_year=rows.as_of_year.iloc[idx]+1, evaluation=CFG["regime"], **META)
        for key, p in probs.items():
            eligible = outside[idx] if key == "window" else True
            frame[key+"_probability"] = np.where(eligible, p[valid], np.nan)
            frame[key+"_event"] = np.where(eligible, observed[key][idx], np.nan)
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def summarize(scores, *, resamples=CFG["bootstrap_resamples"], seed=CFG["seed"]):
    """Unit-weighted paired effects, percentile intervals and two-sided centered-null bootstrap p-values."""
    summary, tests = [], []
    for stratum in ("all", "damaged"):
        data = scores if stratum == "all" else scores[scores.regime.eq(stratum)]
        groups = {family: d.set_index("panel_row_id").sort_index() for family, d in data.groupby("family")}
        candidate = groups["regime_gaussian"]
        identity = ["segment_id", "spatial_block_id", "joint_event", "joint_v31_event", "window_event"]
        if set(groups) != set(FAMILIES) or not candidate.index.is_unique or any(
                not d[identity].equals(candidate[identity]) for d in groups.values()):
            raise ValueError("Unpaired copula scores")
        metrics = {name: dict(family=name, stratum=stratum, n=len(d)) for name, d in groups.items()}
        for key in ("pqi", *THRESHOLDS, "window"):
            mask = np.ones(len(candidate), bool) if key == "pqi" else candidate[key+"_event"].notna().to_numpy()
            sample = BlockSample(candidate.loc[mask, "spatial_block_id"], {"bootstrap": resamples, "seed": seed})
            estimates = {}
            for family, group in groups.items():
                d = group.loc[mask]
                if key == "pqi":
                    losses = {k: d[k].to_numpy(float) for k in PQI_METRICS}
                else:
                    y, p = (d[key+s].to_numpy(float) for s in ("_event", "_probability"))
                    losses = probability_losses(y, p)
                    metrics[family].update({key+"_n": len(d), key+"_positives": int(y.sum()),
                                            key+"_mean_probability": p.mean(),
                                            key+"_one_probability": int((p == 1).sum()),
                                            key+"_one_false_positives": int(((p == 1) & (y == 0)).sum()),
                                            key+"_zero_misses": int(((p == 0) & (y == 1)).sum())})
                estimates[family] = {k: (v.mean(), sample.means(v)) for k, v in losses.items()}
                if key != "pqi":
                    estimates[family]["ece"] = sample.ece(y, p, bins=10)
                metrics[family].update({key+"_"+k: val for k, (val, _) in estimates[family].items()})
            for reference in ("independent", "global_gaussian"):
                for metric, (val, draws) in estimates["regime_gaussian"].items():
                    ref, base = estimates[reference][metric]
                    tests.append(dict(stratum=stratum, n=int(mask.sum()), candidate="regime_gaussian",
                                      reference=reference, metric=key+"_"+metric, delta=val-ref,
                                      **sample.interval(val-ref, draws-base)))
        summary.extend(metrics.values())
    return pd.DataFrame(summary), pd.DataFrame(tests)


def run_copula_benchmark():
    panel = load_panel()
    _validate_inputs(panel)
    fit, prob, _ = split_history(panel, CUTOFF)
    model = ZeroInflatedThreeStateModel(STAGES[PRIMARY]).fit(fit, prob, cutoff=CUTOFF)
    _, calibration = model.predict_marginals(prob, calibration=True)
    copula = RegimeCopula().fit(prob, calibration, cutoff=CUTOFF)
    test = _cohort(panel)
    query = test[test.input_mode.eq("full_5")]
    _, margins = model.predict_marginals(query[feature_columns(query.columns)])
    scores = score_ensembles(query, margins, copula)
    summary, tests = summarize(scores)
    details = dict(cutoff=CUTOFF, evaluation=CFG["regime"], seed=copula.seed, antithetic_draws=copula.samples,
                   student_t_df=copula.df, matrix_order=list(SUBINDICES), correlations=copula.diagnostics,
                   active_order=list(ACTIVE), thresholds=THRESHOLDS, threshold_source=GRADE_SOURCE+" 注1",
                   joint_v31_source="pred_v3_1 critical_thresholds.expressway PCI, other indices Table 4.0.2",
                   pqi_source="JTG 5210-2018 Table 7.4.3, PDF p.23, asphalt expressway SRI option",
                   window_source=WINDOW_SOURCE, window_definition="outside at origin, upper-open, retrospective only",
                   probability="empirical frequency, log-loss clipped to [1e-12, 1-1e-12], 10 equal-width ECE bins",
                   inference="candidate minus reference, paired route-km draws, unadjusted centered two-sided p, +1 correction",
                   **META)
    return scores, summary, tests, details


if __name__ == "__main__":
    folder = ROOT / "results/research/prediction_v3_3/p2"
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / ("copula_"+name) for name in ("scores.parquet", "summary.csv", "bootstrap.csv", "fit.json")]
    if any(p.exists() for p in paths):
        raise FileExistsError("Existing P2 copula experiment")
    rows, means, paired, metadata = run_copula_benchmark()
    rows.to_parquet(paths[0], index=False, compression="zstd")
    means.to_csv(paths[1], index=False)
    paired.to_csv(paths[2], index=False)
    write_json(paths[3], metadata)
