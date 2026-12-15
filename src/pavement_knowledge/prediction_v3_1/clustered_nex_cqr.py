"""Prequential weighted CQR. A spatial block is the unit of temporal replication."""
import numpy as np
import pandas as pd

from . import CFG, INDICES, META, PCI, SUBINDICES, require_history
from .copula_joint_pqi import box_components, studentized_scores

LABELS = (*INDICES, "joint_5")


def descriptors(rows, point):
    risk = point.pci_standard_p_degrade*point.pci_standard_mu_minus
    return rows[["as_of_year", "route_id", "input_mode", "spatial_block_id", "pci_standard_t"]].assign(
        predicted_drop=risk, baseline_gap=rows.pci_standard_t-rows.tau_crit)


def forward_scores(rows, point, model, *, population=None, issued=None, temporal_only=False):
    if (not rows.partition.eq("interval").all() or (not temporal_only and model.used_blocks.intersection(rows.spatial_block_id))
            or rows.as_of_year.lt(model.cutoff).any()):
        raise ValueError("Calibration residuals must be forward predictions on held blocks")
    scores = studentized_scores(rows, point, model.cfg)
    if population is not None:
        # Fixed before seeing the next year's outcome. A spatial split need not
        # sample each route/mode in proportion to its share of the network.
        keys = ["as_of_year", "route_id", "input_mode"]
        counts = population.groupby(keys).size()
        scores["network_units"] = counts.reindex(pd.MultiIndex.from_frame(rows[keys])).to_numpy()
    if issued is not None:
        if not issued.index.equals(rows.index):
            raise ValueError("Misaligned prequential intervals")
        for label in LABELS:
            joint = label == "joint_5"
            indices = SUBINDICES if joint else [label]
            miss = np.zeros(len(rows), bool)
            valid = np.ones(len(rows), bool)
            for name in indices:
                y = rows[f"target_{name}_t1"]
                prefix = name+("_joint" if joint else "_conformal")
                a, b = issued[prefix+"_lo"], issued[prefix+"_hi"]
                valid &= np.isfinite(y+a+b).to_numpy()
                miss |= ((y < a) | (y > b)).to_numpy()
            scores[label+"_issued_miss"] = np.where(valid, miss, np.nan)
    return descriptors(rows, point).join(scores).assign(
        after_eval_year=rows.after_eval_year, partition=rows.partition, panel_row_id=rows.panel_row_id,
        abs_change=(rows.target_pci_standard_t1-rows.pci_standard_t).abs(),
        trained_through=model.cutoff, **META)


def cluster_quantiles(history, query, label, alpha, settings):
    """Each block-year supplies one empirical distribution, not one vote per lane.

    Add one typical local block of test mass (sum_b W_b^2 / sum_b W_b).
    When this would select infinity, use the observed local maximum and expose
    the finite-rank saturation flag. This is a sensitivity rule, not a guarantee.
    """
    valid = history[np.isfinite(history[label])].sort_values("spatial_block_id", kind="stable")
    result = np.full((len(query), 5), np.nan)
    if valid.empty or query.empty:
        return result
    block, ids = pd.factorize(valid.spatial_block_id)
    starts = np.r_[0, np.flatnonzero(np.diff(block))+1]
    size = valid.groupby(["spatial_block_id", "as_of_year"])[label].transform("size").to_numpy()
    year = valid.as_of_year.to_numpy(float)
    mode, modes = pd.factorize(valid.input_mode)
    y, risk = valid.baseline_gap.to_numpy(), valid.predicted_drop.to_numpy()
    order = np.argsort(valid[label].to_numpy(), kind="stable")
    scores = valid[label].to_numpy()[order]
    # Repeated descriptors (especially zero-change ceiling units) have identical weights.
    cols = ["baseline_gap", "predicted_drop", "input_mode", "as_of_year", "spatial_block_id"]
    # The simultaneous box has a single pooled max-score law. Conditioning it
    # on a sparse PCI neighborhood gives a rare PBI jump nearly all the mass.
    pooled = label == "joint_5"
    if pooled:
        cols = cols[-2:]
    code, distinct = pd.factorize(pd.MultiIndex.from_frame(query[cols]), sort=False)
    targets = distinct.to_frame(index=False, name=cols)
    if not pooled:
        targets["mode_code"] = modes.get_indexer(targets.input_mode)
    targets["block_code"] = ids.get_indexer(targets.spatial_block_id)
    output = np.empty((len(targets), result.shape[1]))
    for start in range(0, len(targets), 96):
        part = targets.iloc[start:start+96]
        log_w = (part.as_of_year.to_numpy()[:, None]-year)*np.log(settings["gamma"])
        if not pooled:
            dy = (part.baseline_gap.to_numpy()[:, None]-y)/settings["bandwidth_condition"]
            dr = (part.predicted_drop.to_numpy()[:, None]-risk)/settings["bandwidth_risk"]
            log_w -= .5*(dy*dy+dr*dr)
            log_w += np.where(part.mode_code.to_numpy()[:, None] == mode, 0., np.log(settings["rho_mode"]))
        log_w -= np.log(size)
        if len(ids) > 1:
            same_block = part.block_code.to_numpy()[:, None] == block
            log_w[same_block] = -np.inf
        top = np.max(log_w, axis=1)
        w = np.exp(log_w-top[:, None])
        block_mass = np.add.reduceat(w, starts, axis=1)
        mass = block_mass.sum(axis=1)
        neff = mass**2/(block_mass**2).sum(axis=1)
        rank = (1-alpha)*(1+1/neff)
        cdf = np.cumsum(w[:, order], axis=1)
        # At saturation select the greatest score carrying positive local mass.
        threshold = np.minimum(rank, 1.)*cdf[:, -1]
        pos = (cdf < threshold[:, None]).sum(axis=1).clip(max=len(scores)-1)
        output[start:start+len(part)] = np.column_stack(
            (scores[pos], neff, mass*np.exp(top), np.minimum(rank, 1.), rank > 1))
    return output[code]


class ClusteredNexCQR:
    def __init__(self, cfg=CFG):
        self.cfg, self.settings = cfg, cfg["cqr"]
        s = self.settings
        if not (0 < s["rho_mode"] <= 1 and 0 < s["gamma"] <= 1
                and min(s["bandwidth_condition"], s["bandwidth_risk"]) > 0):
            raise ValueError("Invalid kernel weights")

    def fit(self, history, *, cutoff, excluded=()):
        require_history(history, cutoff, partition="interval", excluded=excluded)
        if (history.empty or history.panel_row_id.duplicated().any()
                or not history.trained_through.le(history.as_of_year).all()):
            raise ValueError("Missing, repeated or non-forward calibration records")
        self.history, self.cutoff, self.tracking = history.copy(), cutoff, []
        s = self.settings
        self.alpha = {}
        for name in LABELS:
            nominal = s["alpha_joint" if name == "joint_5" else "alpha"]
            alpha = nominal
            for year, current in history.groupby("as_of_year", sort=True):
                past = history[history.after_eval_year <= year]
                observed = current[current[name].notna()]
                if observed.empty or not past[name].notna().any():
                    continue
                if "network_units" in history:
                    # Target the unit-average error of the historical network,
                    # including the guard and OOD widening actually issued.
                    observed = observed.dropna(subset=[name+"_issued_miss"])
                    if observed.empty:
                        continue
                    group = observed.groupby(["route_id", "input_mode"])
                    count = group[name].transform("size")
                    if (group.network_units.nunique().ne(1).any() or not observed.network_units.ge(count).all()):
                        raise ValueError("Invalid historical route/mode population")
                    weights = observed.network_units/count
                    error = np.average(observed[name+"_issued_miss"], weights=weights)
                    scheme = "network_units"
                else:
                    # Equal-block control, also usable for a score-only archive.
                    r = cluster_quantiles(past, observed, name, alpha, s)[:, 0]
                    misses = observed[name].to_numpy() > r
                    error = pd.Series(misses, index=observed.index).groupby(observed.spatial_block_id).mean().mean()
                    scheme = "equal_blocks"
                step = s["eta_joint"] if name == "joint_5" else s["eta_aci"]
                new = np.clip(alpha+step*(nominal-error), .01, .49)
                self.tracking.append(dict(indicator=name, as_of_year=year, observed_through=year+1,
                                          n=len(observed), weighting=scheme, alpha=alpha,
                                          miscoverage=error, alpha_next=new))
                alpha = new
            self.alpha[name] = float(alpha)
        return self

    def predict(self, rows, point, *, widen=None, compare=False):
        if rows.as_of_year.lt(self.cutoff).any():
            raise ValueError("CQR calibrated on later outcomes")
        query = descriptors(rows, point)
        full = rows.input_mode.eq("full_5").to_numpy()
        lo, hi, minus, plus, boundary = box_components(rows, point, self.cfg)
        widen = np.ones(len(rows)) if widen is None else np.asarray(widen)
        if np.any(widen < 1):
            raise ValueError("The OOD option can only widen a box")
        out = dict(predicted_drop=query.predicted_drop, baseline_tier=np.digitize(query.baseline_gap, [0., 6.]),
                   risk_tier=np.take(["low", "mid", "high"], np.digitize(query.predicted_drop,
                                     np.quantile(self.history.predicted_drop, [1/3, 2/3]))))
        for name in LABELS:
            joint = name == "joint_5"
            use = full if joint else np.isfinite(lo[:, INDICES.index(name)])
            values = np.full((len(rows), 5), np.nan)
            values[use] = cluster_quantiles(self.history, query[use], name, self.alpha[name], self.settings)
            radius, neff, mass, rank, saturated = values.T
            out[name+"_neff"], out[name+"_weight_sum"] = neff, mass
            out[name+"_depth"] = np.where(np.isfinite(radius), 1., np.nan)
            out[name+"_rank_saturated"] = saturated
            out[name+"_radius"] = radius
            if joint:
                out["joint_5_u_star"] = rank
            for i in SUBINDICES if joint else [name]:
                j = INDICES.index(i)
                prefix = i+("_joint" if joint else "_conformal")
                if joint:
                    out[prefix+"_radius"] = radius
                a, b = lo[:, j]-radius*minus[:, j], hi[:, j]+radius*plus[:, j]
                b = np.where(boundary[:, j] & np.isfinite(radius), 100., b)
                # Project a crossed signed correction onto a singleton.
                mid = (a+b)/2
                a, b = np.minimum(a, mid), np.maximum(b, mid)
                extra = (widen-1)*np.maximum((b-a)/2, self.settings["scale_min"][i])
                out[prefix+"_lo"], out[prefix+"_hi"] = (a-extra).clip(0, 100), (b+extra).clip(0, 100)
        # In the pre-specified low-condition fallback stratum, recovery is
        # confounded with treatment. Include a local persistence interval too.
        low = rows.input_mode.eq("pci_fallback") & query.baseline_gap.lt(0)
        if compare:
            for side in ("lo", "hi"):
                out["pci_kernel_"+side] = out[PCI+"_conformal_"+side].copy()
        guard = np.full(len(rows), np.nan)
        if low.any():
            guard[low] = cluster_quantiles(self.history, query[low], "abs_change",
                                           self.settings["alpha"], self.settings)[:, 0]
            for side, sign, envelope in [("lo", -1, np.minimum), ("hi", 1, np.maximum)]:
                values = out[PCI+"_conformal_"+side]
                bound = (rows.pci_standard_t.to_numpy()+sign*guard*widen).clip(0, 100)
                values[low] = envelope(values[low], bound[low])
        out["pci_persistence_radius"] = guard
        return pd.DataFrame(out, index=rows.index)
