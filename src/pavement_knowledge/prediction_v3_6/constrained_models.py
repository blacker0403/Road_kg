"""硬约束表格模型与独立条件养护头。U/S 仅用于封存协议对照。"""

import copy

import lightgbm as lgb
import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from scipy.optimize import minimize
from scipy.special import expit
from sklearn.linear_model import LogisticRegression

from pavement_knowledge.prediction_v3_5 import neural_hybrid as nh

from . import CFG
from ._shared import BLOCK, CORE, END, ds
from .dual_calibration import calibrate, marginal_and_raw

_N2 = CFG["conditional"]

SEEDS = tuple(CFG["conditional"]["seeds"])
MODES = ("U", "S(0.5)", "S(2.0)", "S(10.0)", "H")


def split(g, seed=CFG["seed"]):
    blocks = np.unique(g[BLOCK])
    if len(blocks) < 2:
        raise ValueError("spatial split requires two independent blocks")
    held = np.random.default_rng(seed).permutation(blocks)[
        : max(1, round(len(blocks) * CFG["calibration"]["spatial_fraction"]))
    ]
    m = g[BLOCK].isin(held)
    return g[~m].reset_index(drop=True), g[m].reset_index(drop=True)


def penalty(mode):
    return float(mode[2:-1]) if mode.startswith("S(") else 0.0


def init_h(y):
    return np.log(np.expm1(max(0.05, -np.median(y))))


def derivatives(f, y, mode, tau=0.5, bw=CFG["b4"]["bandwidth"]):
    hard = mode == "H"
    lam = penalty(mode)
    delta = -np.logaddexp(0, f) if hard else f
    jac = -expit(f) if hard else 1.0
    r = delta - y
    p = expit(r / bw)
    pos = np.maximum(delta, 0)
    val = bw * np.logaddexp(0, r / bw) - tau * r + lam * pos**2
    grad = (p - tau + 2 * lam * pos) * jac
    hess = (p * (1 - p) / bw + 2 * lam * (delta > 0)) * jac**2
    return val, grad, np.maximum(hess, CFG["b4"]["hessian_floor"])


def linear(X, y, V, mode, tau):
    def fun(beta):
        f = X @ beta[1:] + beta[0]
        val, grad, _ = derivatives(f, y, mode, tau, CFG["b3"]["bandwidth"])
        return val.mean() + CFG["b3"]["l2"] * (beta[1:] @ beta[1:]), np.r_[
            grad.mean(), X.T @ grad / len(y) + 2 * CFG["b3"]["l2"] * beta[1:]
        ]

    initial = np.zeros(X.shape[1] + 1)
    initial[0] = init_h(y) if mode == "H" else np.quantile(y, tau)
    res = minimize(
        fun,
        initial,
        jac=True,
        method="L-BFGS-B",
        options={k: CFG["b3"][k] for k in ("maxiter", "ftol", "maxls")},
    )
    if not res.success:
        raise ArithmeticError(res.message)
    f = res.x[0] + V @ res.x[1:]
    return -np.logaddexp(0, f) if mode == "H" else f


def boost(X, y, V, mode, tau=0.5, *, seed=CFG["seed"]):
    cfg = CFG["b4"]
    if len(y) < cfg["constant_below"] or not np.ptp(y) or not np.any(np.ptp(X, axis=0)):
        return np.full(
            len(V), min(0, np.median(y)) if mode == "H" else np.quantile(y, tau)
        )
    pars = dict(
        cfg["parameters"],
        seed=seed,
        min_data_in_leaf=max(
            cfg["leaf_min"], min(cfg["leaf_max"], len(y) // cfg["leaf_divisor"])
        ),
    )
    if tau != 0.5:
        pars.update(objective="quantile", alpha=tau)
        m = lgb.train(pars, lgb.Dataset(X, label=y), num_boost_round=cfg["tail_rounds"])
        return m.predict(V, num_threads=1)
    offset = init_h(y) if mode == "H" else np.median(y)

    def obj(f, d):
        return derivatives(f, d.get_label(), mode)[1:]

    def evaluate(f, d):
        return (
            "smooth_penalized",
            float(derivatives(f, d.get_label(), mode)[0].mean()),
            False,
        )

    data = lgb.Dataset(X, label=y, init_score=np.full(len(y), offset))
    pars["objective"] = obj
    model = lgb.train(
        pars, data, num_boost_round=cfg["rounds"], feval=evaluate, valid_sets=[data]
    )
    f = model.predict(V, raw_score=True, num_threads=1) + offset
    return -np.logaddexp(0, f) if mode == "H" else f


def tabular(train, cur, engine, feature, modes):
    tr, cal = split(train[train.data_subclass.eq(ds.C1A)])
    val = pd.concat([cal, cur], ignore_index=True)
    fx = ds.extract_features(tr, feature)
    fv = ds.extract_features(val, feature).reindex(columns=fx.columns)
    scale = ds.FoldScaler().fit(fx)
    X, V = scale.transform(fx), scale.transform(fv)
    keep = np.ptp(X, axis=0) > 0
    X, V = np.ascontiguousarray(X[:, keep]), np.ascontiguousarray(V[:, keep])
    fit = linear if engine == "B3" else boost
    qs = {mode: np.full((len(val), 4, 3), np.nan) for mode in modes}
    for j, k in enumerate(CORE):
        y = tr["d_" + k].to_numpy(float)
        ok = np.isfinite(y) & tr[k].notna().to_numpy()
        if not ok.any():
            continue
        a, b = X[ok], y[ok]
        low, high = [fit(a, b, V, "U", tau) for tau in (0.1, 0.9)]
        for mode, q in qs.items():
            q[:, j] = (
                np.column_stack([low, fit(a, b, V, mode, 0.5), high])
                + val[k].to_numpy()[:, None]
            )
    z = tr.z_deg.to_numpy()
    risk = (
        LogisticRegression(max_iter=CFG["risk"]["max_iter"])
        .fit(X, z)
        .predict_proba(V[len(cal) :])[:, 1]
        if np.ptp(z) and X.shape[1]
        else z.mean()
    )
    return {m: calibrate(cal, cur, q, risk, m == "H") for m, q in qs.items()}


class Dual(nh.Dual):
    def __init__(self, columns, counts, mode, graph=True):
        super().__init__(
            nh.N4_Phys_ST_Net if graph else nh.N2_Phys_FT_Transformer,
            columns,
            nh.PARENTS,
            counts,
        )
        self.mode = mode
        if mode == "H":
            with torch.no_grad():
                self.natural.bias[:4].fill_(-1.0)

    def forward(self, x, lag, edge, start, action):
        h = self.encoder(x, lag, edge)
        mu, lo, hi = self.natural(h).chunk(3, 1)
        center = start - F.softplus(mu) if self.mode == "H" else start + mu
        q = nh.bands(center, lo, hi)
        m = action >= 0
        if m.any():
            q[m] = self.maint(h[m], action[m], start[m])
        return q, self.risk(h).flatten()


class Data(nh.Data):
    def __init__(self, g, origin, graph, train, seed):
        self.x, self.lag, self.start = origin
        self.a = torch.tensor(
            pd.Categorical(g.raw_measure_name, categories=list(ds.FAMILY)).codes,
            dtype=torch.long,
        )
        self.z = torch.tensor(g.z_deg.fillna(0).to_numpy(), dtype=torch.float32)
        y = g[END].to_numpy(float)
        self.mask = torch.tensor(np.isfinite(y) & g[CORE].notna().to_numpy())
        self.y = torch.tensor(np.nan_to_num(y), dtype=torch.float32)
        self.rng = np.random.default_rng(seed)
        self.graph = nh.edges(g) if graph else None
        self.batch = nh.batches(
            len(g), self.graph, self.rng, _N2["batch"][0 if train else 1]
        )


class Loss(nh.Loss):
    def __call__(self, model, data, idx, q, logit):
        if (data.a[idx] >= 0).all():
            err = data.y[idx, :, None] - q
            pin = (self.tau * err + (-err).relu()).mean(2)
            mask = data.mask[idx]
            return (
                (pin * mask).sum(1) / mask.sum(1).clamp_min(1) * self.tw[data.a[idx]]
            ).mean() + _N2["offset_penalty"] * model.maint.offsets().square().sum()
        base = super().__call__(model, data, idx, q, logit)
        lam = penalty(model.mode)
        if not lam:
            return base
        delta = q[:, :, 1] - data.start[idx]
        return base + lam * delta[data.mask[idx]].relu().square().mean()


def neural(
    train, cur, panel, mode, seeds=SEEDS, epochs=_N2["epochs"], maintenance=False
):
    """Independent conditional N2 fit shared across modes (no natural penalties on C2)."""
    g = train[train.data_subclass.eq(ds.C2 if maintenance else ds.C1A)]
    tr, cal = split(g)
    actions = list(ds.FAMILY) if maintenance else [None]
    x = pd.concat(
        [tr, cal, *[cur.assign(raw_measure_name=a) for a in actions]], ignore_index=True
    )
    lag = ds.build_causal_lags(panel)
    lag.index = pd.MultiIndex.from_frame(panel[ds.KEY])
    lag = lag.reindex(pd.MultiIndex.from_frame(x[ds.KEY])).reset_index(drop=True)
    xx = ds.extract_features(x, "F0")
    parts = np.split(np.arange(len(x)), [len(tr), len(tr) + len(cal)])
    train_d, valid_d, test_d = [
        Data(x.iloc[ids], org, not maintenance, i == 0, 42)
        for i, (ids, org) in enumerate(zip(parts, nh.origins(x, xx, lag, parts)))
    ]
    counts = torch.bincount(train_d.a[train_d.a >= 0], minlength=len(ds.FAMILY))
    loss = Loss(train_d, counts)
    outputs = []
    for seed in seeds:
        torch.manual_seed(seed)
        rng = np.random.default_rng(seed)
        model = Dual(list(xx), counts, mode, not maintenance)
        opt = torch.optim.AdamW(
            model.parameters(),
            lr=_N2["learning_rate"] if maintenance else 0.003,
            weight_decay=_N2["weight_decay"],
            foreach=True,
        )
        schedule = torch.optim.lr_scheduler.CosineAnnealingLR(
            opt, T_max=epochs, eta_min=_N2["eta_min"]
        )
        best = ref = np.inf
        for epoch in range(epochs):
            model.train()
            for i in rng.permutation(len(train_d.batch)):
                ix, edge = train_d.batch[i]
                opt.zero_grad(set_to_none=True)
                q, p = model(*train_d.feed(ix, edge))
                cost = loss(model, train_d, ix, q, p)
                cost.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), _N2["clip"])
                opt.step()
            schedule.step()
            val = nh.infer(model, valid_d, loss)[2]
            if not np.isfinite(val):
                raise ArithmeticError("invalid validation loss")
            if val < best:
                best = val
                state = copy.deepcopy(model.state_dict())
            if val < ref * _N2["improved"]:
                ref = val
                anchor = epoch
            if epoch - anchor >= _N2["patience"]:
                break
        model.load_state_dict(state)
        raw, p, *_ = nh.infer(model, test_d)
        outputs.append((nh.infer(model, valid_d)[0], raw, p, epoch + 1))
    cq, raw, p = [np.mean(a, axis=0) for a in list(zip(*outputs))[:3]]
    result = {}
    for action, q, r in zip(
        actions, np.split(raw, len(actions)), np.split(p, len(actions))
    ):
        f = calibrate(
            cal,
            cur,
            np.concatenate([cq, q]),
            r if not maintenance else np.nan,
            mode == "H" and not maintenance,
        )
        f.attrs.update(epochs=[a[-1] for a in outputs], seeds=list(seeds))
        result[action] = f
    return result if maintenance else result[None]


def fit_hard_tabular(
    train,
    cur,
    engine="B4",
    feature="F0",
    *,
    observed_pairs=None,
    seed=CFG["seed"],
    current_only=False,
):
    """Return aligned (current, natural holdout, observed holdout) before joint CQR."""
    if engine in {"Ensemble(B3-H,B4-H)", "Ensemble(B3-H, B4-H)"}:
        fits = [
            fit_hard_tabular(
                train,
                cur,
                e,
                feature,
                observed_pairs=observed_pairs,
                seed=seed,
                current_only=current_only,
            )
            for e in ("B3", "B4")
        ]
        return tuple(average_raw(a, b) for a, b in zip(*fits))
    if engine not in {"B3", "B4"}:
        raise ValueError(engine)
    _check_cutoff(train, cur)
    if observed_pairs is not None:
        _check_cutoff(observed_pairs, cur)
    strict = "natural_weight" in train
    if strict:
        if observed_pairs is None:
            observed_pairs = train
        train = train[train.natural_weight.gt(0)]
    tr, cal = split(train[train.data_subclass.eq(ds.C1A)], seed)
    pool = train if observed_pairs is None else observed_pairs
    obs = pool[pool[BLOCK].isin(cal[BLOCK])].reset_index(drop=True)
    val = pd.concat([cal, obs, cur], ignore_index=True)
    fx = ds.extract_features(tr, feature)
    fv = ds.extract_features(val, feature).reindex(columns=fx.columns)
    scale = ds.FoldScaler().fit(fx)
    X, V = scale.transform(fx), scale.transform(fv)
    keep = np.ptp(X, axis=0) > 0
    X, V = np.ascontiguousarray(X[:, keep]), np.ascontiguousarray(V[:, keep])
    from functools import partial

    fit = linear if engine == "B3" else partial(boost, seed=seed)
    q = np.full((len(val), 4, 3), np.nan)
    for j, k in enumerate(CORE):
        y = tr["d_" + k].to_numpy(float)
        ok = np.isfinite(y) & tr[k].notna().to_numpy()
        if not ok.any() or (strict and ok.sum() < CFG["routing"]["min_metric_pairs"]):
            continue
        a, b = X[ok], y[ok]
        lo, hi = [fit(a, b, V, "U", tau) for tau in (0.1, 0.9)]
        q[:, j] = (
            np.column_stack([lo, fit(a, b, V, "H", 0.5), hi])
            + val[k].to_numpy()[:, None]
        )
    z = tr.d_pci_standard.lt(-CFG["risk"]["degradation"]).astype(int).to_numpy()
    risk = (
        LogisticRegression(max_iter=CFG["risk"]["max_iter"])
        .fit(X, z)
        .predict_proba(V)[:, 1]
        if np.ptp(z) and X.shape[1]
        else np.full(len(val), z.mean())
    )
    return marginal_and_raw(
        cal, obs, cur, q, risk, seed=seed, current_only=current_only
    )


def _check_cutoff(pairs, cur):
    origin = cur.evaluation_year.max()
    if (
        not cur.evaluation_year.eq(origin).all()
        or not pairs.end_year.le(origin).fillna(False).all()
        or not (pairs.evaluation_year + 1).eq(pairs.end_year).fillna(False).all()
    ):
        raise ValueError("non-consecutive pair or future label")


def average_raw(a, b):
    """The point, raw tails and probabilities are averaged before joint CQR."""
    fixed = [
        "segment_id",
        "route_id",
        BLOCK,
        "segment_length_m",
        "evaluation_year",
        "end_year",
        "pqi_end",
    ]
    keys = a.columns.intersection(fixed)
    if not a[keys].equals(b[keys]):
        raise ValueError("misaligned ensemble members")
    columns = a.columns.difference(fixed)
    avg = a.copy()
    avg[columns] = (a[columns] + b[columns]) * 0.5
    return avg


def fit_conditional_head(
    train, cur, panel, treatment=None, *, seeds=SEEDS, epochs=_N2["epochs"]
):
    """Train independent N2 weights. Never expose conditional values as natural anchors."""
    _check_cutoff(train, cur)
    if panel.evaluation_year.gt(cur.evaluation_year.max()).any():
        raise ValueError("future lag panel")
    if not {"maint_weight", "natural_weight"} <= set(train):
        raise ValueError("explicit treatment weights required")
    use = (
        train.maint_weight.gt(0)
        & train.natural_weight.eq(0)
        & train.data_subclass.eq(ds.C2)
    )
    g = train.loc[use & train.raw_measure_name.isin(ds.FAMILY)]
    count = g.groupby("raw_measure_name")[["d_pci_standard", "d_pqi"]].count()
    actions = count.index[
        (count.d_pci_standard >= _N2["min_pci"]) & (count.d_pqi >= _N2["min_pqi"])
    ]
    g = g[g.raw_measure_name.isin(actions)]
    chosen = [a for a in actions if treatment is None or a == treatment]
    if not chosen or g[BLOCK].nunique() < 2:
        return pd.DataFrame(
            columns=["segment_id", "route_id", "treatment", "scenario_only"]
        )
    fitting, _ = split(g)
    chosen = [a for a in chosen if a in set(fitting.raw_measure_name)]
    if not chosen:
        return pd.DataFrame(
            columns=["segment_id", "route_id", "treatment", "scenario_only"]
        )
    with torch.random.fork_rng(devices=[]):
        heads = neural(g, cur, panel, "U", seeds=seeds, epochs=epochs, maintenance=True)
    return pd.concat(
        [
            heads[a].assign(
                treatment=a,
                scenario_only=True,
                model="N2",
                knowledge_kind="model_prediction",
            )
            for a in chosen
        ],
        ignore_index=True,
    )
