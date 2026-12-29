"""B3 and B4 change quantiles, with a separate natural PCI risk model."""

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupShuffleSplit
from threadpoolctl import threadpool_limits

from . import CFG
from . import panel_builder as ds

SEED = 42


def residual_band(center, err):
    lo, hi = np.quantile(err, [0.1, 0.9])
    return center[:, None] + np.array([min(lo, 0), 0.0, max(hi, 0)])


def emp_bayes(tr, te, k):
    """Robust recovery ratio. Partial pooling to family; unknown family uses global."""
    head = 100 - tr[k].to_numpy()
    y = (tr[k + "_end"] - tr[k]).to_numpy()
    rho = np.clip(y / np.maximum(head, 1.0), -1, 1)
    measures = tr.raw_measure_name.to_numpy()
    rates = {}
    for a, f in ds.FAMILY.items():
        same = measures == a
        parent = tr.family.eq(f).to_numpy()
        mean = rho[parent].mean() if parent.any() else rho.mean()
        rates[a] = (rho[same].sum() + 30 * mean) / (same.sum() + 30)
    err = y - head * tr.raw_measure_name.map(rates).to_numpy()
    pred = (100 - te[k].to_numpy()) * te.raw_measure_name.map(rates).to_numpy()
    out = residual_band(pred, err)
    for a in rates:
        m = te.raw_measure_name.eq(a).to_numpy()
        if (measures == a).sum() >= 20:
            out[m] = residual_band(pred[m], err[measures == a])
    return out


def treatment_x(g, k):
    h = (100 - g[k].to_numpy()) / 10
    cols = []
    for key, levels in [
        ("family", sorted(set(ds.FAMILY.values()))),
        ("raw_measure_name", list(ds.FAMILY)),
    ]:
        for level in levels:
            a = g[key].eq(level).to_numpy(dtype=float)
            cols.extend([a, a * h])
    return np.column_stack(cols)


def linear(X, y, w, V, tau, log):
    """L2 regularization + differentiable pinball (softplus bandwidth 0.02 point)."""
    X = np.ascontiguousarray(np.column_stack((np.ones(len(y)), X)))
    w = w / w.sum()

    def fun(b):
        r = X @ b - y
        loss = 0.02 * np.logaddexp(0, r / 0.02) - tau * r
        grad = X.T @ (w * (expit(r / 0.02) - tau))
        grad[1:] += 0.01 * b[1:]
        return w @ loss + 0.005 * (b[1:] @ b[1:]), grad

    init = np.zeros(X.shape[1])
    init[0] = np.quantile(y, tau)
    fit = minimize(
        fun, init, jac=True, method="L-BFGS-B", options={"maxiter": 250, "ftol": 1e-8, "gtol": 1e-5}
    )
    if not fit.success:
        fit = minimize(
            fun,
            fit.x,
            jac=True,
            method="L-BFGS-B",
            options={"maxiter": 400, "ftol": 1e-8, "gtol": 1e-5, "maxcor": 30},
        )
    if not fit.success:
        raise RuntimeError(fit.message)
    log.append({"alpha": tau, "best_iteration": fit.nit, "solver": "pinball", "converged": fit.success})
    return fit.x[0] + V @ fit.x[1:]


def scale(X, V, w):
    prep = ds.FoldScaler().fit(X, w)
    return prep.transform(X), prep.transform(V)


def balance(treatments):
    weights = treatments.map(treatments.value_counts()).to_numpy(dtype=float) ** (-0.5)
    return weights / weights.mean()


def boost(X, y, w, V, groups, maint, taus, log, treatments=None):
    """Inner group stop, then refit all outer-training data for chosen round count."""
    fit, val = next(GroupShuffleSplit(n_splits=1, test_size=0.18, random_state=SEED).split(X, groups=groups))
    overlap = len(set(groups[fit]) & set(groups[val]))
    assert not overlap
    fit_w = balance(treatments.iloc[fit]) if maint else w[fit]
    A, B = scale(X[fit], X[val], fit_w)
    U, W = scale(X, V, w)
    preds = []
    for tau in taus:
        opts = {
            "n_estimators": 100,
            "learning_rate": 0.07,
            "num_leaves": 9 if maint else 19,
            "min_child_samples": 10 if maint else 55,
            "reg_lambda": 1.0,
            "max_bin": 63,
            "random_state": SEED,
            "n_jobs": 1,
            "deterministic": True,
            "force_col_wise": True,
            "verbosity": -1,
        }
        if tau is not None:
            model = lgb.LGBMRegressor(**opts, objective="quantile", alpha=tau)
        else:
            model = lgb.LGBMClassifier(**opts, objective="binary")
        if tau is None and len(np.unique(y[fit])) == 1:
            # The held-out block may contain the only positive outcome. Never move it into training.
            model.fit(U, y, sample_weight=w)
            preds.append(model.booster_.predict(W, num_threads=1))
            continue
        model.fit(
            A,
            y[fit],
            sample_weight=fit_w,
            eval_X=B,
            eval_y=y[val],
            eval_sample_weight=[balance(treatments.iloc[val]) if maint else w[val]],
            callbacks=[lgb.early_stopping(10, verbose=False)],
        )
        n = model.best_iteration_
        log.append(
            {
                "alpha": tau,
                "best_iteration": n,
                "solver": "boost",
                "inner_n": len(fit),
                "valid_n": len(val),
                "inner_block_overlap": overlap,
            }
        )
        model.set_params(n_estimators=n)
        model.fit(U, y, sample_weight=w)
        preds.append(model.booster_.predict(W, num_threads=1))
    return np.column_stack(preds)


def risk_pred(tr, te, X, V, w, model, log):
    y = tr.z_deg.to_numpy()
    if len(np.unique(y)) == 1 or tr.spatial_block_1km_id.nunique() < 2:
        return np.full(len(te), np.average(y, weights=w))
    if model == 3:
        return boost(X, y, w, V, tr.spatial_block_1km_id.to_numpy(), False, [None], log)[:, 0]
    X, V = scale(X, V, w)
    return (
        LogisticRegression(C=0.5, max_iter=1000, random_state=SEED)
        .fit(X, y, sample_weight=w)
        .predict_proba(V)[:, 1]
    )


def predict_channel(tr, te, k, X, V, w, model, maint, log):
    # Fit changes on paired measurements. Missing test origin: train median anchor.
    te = te.copy()
    te[k] = te[k].fillna(tr[k].median())
    y = (tr[k + "_end"] - tr[k]).to_numpy()
    start = te[k].to_numpy()[:, None]
    if model == 3 and tr.spatial_block_1km_id.nunique() < 2:
        return start + (emp_bayes(tr, te, k) if maint else residual_band(np.zeros(len(te)), y))
    if maint:
        X = np.column_stack((X, treatment_x(tr, k)))
        V = np.column_stack((V, treatment_x(te, k)))
    if model == 2:
        X, V = scale(X, V, w)
        pred = np.column_stack([linear(X, y, w, V, tau, log) for tau in ds.TAU])
    else:
        if maint:
            w = balance(tr.raw_measure_name)
        pred = boost(X, y, w, V, tr.spatial_block_1km_id.to_numpy(), maint, ds.TAU, log, tr.raw_measure_name)
    if maint:
        unseen = ~te.raw_measure_name.isin(tr.raw_measure_name)
        if unseen.any():
            pred[unseen] = emp_bayes(tr, te[unseen], k)
    return start + pred


def fit_baseline(train, current, *, engine, scenario_treatment=None):
    model, group = {"b3_linear": (2, CFG["b3_feature_set"]), "b4_lgbm": (3, CFG["b4_feature_set"])}[engine]
    features = ds.extract_features(train, group)
    group = "F0" if features.shape[1] == 45 else group
    x = features.to_numpy(float)
    v = (
        ds.extract_features(pd.concat([train, current], ignore_index=True), group)
        .iloc[len(train) :]
        .to_numpy(float)
    )
    te = current.assign(raw_measure_name=scenario_treatment, family=ds.FAMILY.get(scenario_treatment))
    treatment = train.data_subclass.eq(ds.C2).to_numpy()
    maint = scenario_treatment is not None
    if maint and (scenario_treatment not in ds.FAMILY or treatment.sum() < CFG["min_c2_samples"]):
        raise ValueError("scenario_treatment requires a supported C2 maintenance head")
    core = np.full((len(te), 4, 3), np.nan)
    with threadpool_limits(limits=1):
        for j, k in enumerate(ds.CORE):
            use = (treatment == maint) & train[k].notna().to_numpy() & train[k + "_end"].notna().to_numpy()
            if use.any():
                core[:, j] = predict_channel(
                    train[use], te, k, x[use], v, np.ones(use.sum()), model, maint, []
                )
        risk = risk_pred(train[~treatment], te, x[~treatment], v, np.ones((~treatment).sum()), model, [])
    out = ds.prediction_frame(current, core, risk)
    out.attrs.update(feature_set=group, active_feature_count=features.shape[1])
    return out
