"""Hybrid-F0. Fit and calibrate within disjoint kilometre blocks, on CPU."""

import copy
from threading import Lock

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from joblib import Parallel, delayed
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from sklearn.model_selection import train_test_split
from threadpoolctl import threadpool_limits
from torch import nn

from . import CFG
from . import panel_builder as ds

PARENTS = [list(dict.fromkeys(ds.FAMILY.values())).index(f) for f in ds.FAMILY.values()]
DEVICE = torch.device("cpu")


def token_groups(columns):
    groups = [[] for _ in range(9)]
    for i, k in enumerate(columns):
        if i >= 45:
            j = 7 if i < 50 else 8
        elif k in ("pci_standard", "dr_standard_pct", "pci_is_100", "has_any_distress"):
            j = 0
        elif k in ("rqi", "rdi", "sri", "pbi", "pssi") or k.startswith("is_obs"):
            j = 1
        elif "crack" in k:
            j = 2
        elif "raveling" in k or "pothole" in k:
            j = 3
        elif "patch" in k:
            j = 4
        elif k in ("lane_rank", "direction_code", "is_primary_lane_ab"):
            j = 6
        else:
            j = 5
        groups[j].append(i)
    return [g for g in groups if g]


class Residual(nn.Module):
    def __init__(self):
        super().__init__()
        self.ff = nn.Sequential(
            nn.LayerNorm(64), nn.Linear(64, 96), nn.SiLU(), nn.Dropout(0.15), nn.Linear(96, 64)
        )

    def forward(self, h):
        return h + self.ff(h)


class CLSLayer(nn.TransformerEncoderLayer):
    """Pre-norm. Last layer computes just the CLS query; all keys/values retained."""

    last = False

    def forward(self, src, src_mask=None, src_key_padding_mask=None, is_causal=False):
        z = self.norm1(src)
        query = z[:, :1] if self.last else z
        show = self.last and not self.training
        att, weights = self.self_attn(query, z, z, need_weights=show)
        if show:
            self.attention = weights[:, 0].detach()
        x = (src[:, :1] if self.last else src) + self.dropout1(att)
        return x + self._ff_block(self.norm2(x))


class N2_Phys_FT_Transformer(nn.Module):
    def __init__(self, columns):
        super().__init__()
        groups = token_groups(columns)
        self.register_buffer("order", torch.tensor([item for group in groups for item in group]))
        self.widths = [len(g) for g in groups]
        self.proj = nn.ModuleList(nn.Linear(w, 48) for w in self.widths)
        self.cls = nn.Parameter(torch.randn(1, 1, 48) * 0.02)
        layer = CLSLayer(48, 4, 96, 0.15, activation="gelu", batch_first=True, norm_first=True)
        self.layers = nn.TransformerEncoder(layer, 2, enable_nested_tensor=False)
        self.layers.layers[1].last = True
        self.out = nn.Sequential(nn.LayerNorm(48), nn.Linear(48, 64), nn.SiLU())

    def forward(self, x, lag, edge):
        parts = x.index_select(1, self.order).split(self.widths, 1)
        z = torch.stack([p(a) for a, p in zip(parts, self.proj)], 1)
        h = self.layers(torch.cat([self.cls.expand(len(x), -1, -1), z], 1))
        return self.out(h[:, 0])


class Message(nn.Module):
    def __init__(self):
        super().__init__()
        self.project = nn.Linear(64, 16)
        self.value = nn.Sequential(nn.Linear(18, 64), nn.SiLU(), nn.Dropout(0.15))
        self.gate = nn.Linear(82, 64)

    def forward(self, h, edge):
        src, dst, w, geometry = edge
        v = self.project(h)
        agg = v.new_zeros(v.shape).index_add_(0, src, v.index_select(0, dst) * w)
        msg = torch.cat([agg, geometry[:, :2]], 1)
        gate = self.gate(torch.cat([h, msg], 1)).sigmoid() * geometry[:, 2:]
        return h + gate * (self.value(msg) - h)


class N3_Phys_Corridor_GNN(nn.Module):
    def __init__(self, columns):
        super().__init__()
        self.node = nn.Sequential(nn.Linear(len(columns), 64), nn.SiLU(), Residual())
        self.layers = nn.ModuleList([Message(), Message()])
        self.norm = nn.LayerNorm(64)

    def fuse(self, h, lag):
        return h

    def forward(self, x, lag, edge):
        h = self.fuse(self.node(x), lag)
        for layer in self.layers:
            h = layer(h, edge)
        return self.norm(h)


class N4_Phys_ST_Net(N3_Phys_Corridor_GNN):
    def __init__(self, columns):
        super().__init__(columns)
        self.time = nn.Sequential(nn.Linear(8, 64), nn.SiLU(), nn.Dropout(0.15), nn.Linear(64, 64))
        self.gate = nn.Linear(72, 64)

    def fuse(self, h, lag):
        return h + lag[:, :1] * self.gate(torch.cat([h, lag], 1)).sigmoid() * self.time(lag)


class Maintenance(nn.Module):
    def __init__(self, parents, counts):
        super().__init__()
        self.register_buffer("parents", torch.as_tensor(parents, dtype=torch.long))
        self.register_buffer("seen", torch.as_tensor(counts) > 0)
        self.register_buffer(
            "family_seen", torch.bincount(self.parents[self.seen], minlength=max(parents) + 1) > 0
        )
        self.family = nn.Parameter(torch.randn(max(parents) + 1, 12) * 0.1)
        self.delta = nn.Parameter(torch.zeros(len(counts), 12))
        self.net = nn.Sequential(nn.Linear(76, 64), nn.SiLU(), nn.Linear(64, 16))
        self.register_buffer("c", torch.tensor([3.0, 2.0, 3.0, 5.0]))

    def offsets(self):
        return self.delta * self.seen[:, None]

    def embeddings(self):
        mean = self.family[self.family_seen].mean(0)
        parent = torch.where(self.family_seen[:, None], self.family, mean)
        return parent[self.parents] + self.offsets()

    def forward(self, h, a, start):
        e = self.embeddings().index_select(0, a)
        r, g, l, u = self.net(torch.cat([h, e], 1)).chunk(4, 1)
        return bands(start + r.sigmoid() * (100 - start) + self.c * g.tanh(), l, u)


def bands(center, lower, upper):
    return torch.stack((center - F.softplus(lower), center, center + F.softplus(upper)), 2).clamp(0, 100)


class Dual(nn.Module):
    def __init__(self, model, columns, parents, counts):
        super().__init__()
        self.encoder = model(columns)
        self.natural = nn.Linear(64, 12)
        self.risk = nn.Linear(64, 1)
        self.maint = Maintenance(parents, counts)
        self.drop = nn.Dropout(0.25)

    def forward(self, x, lag, edge, start, action):
        if x.size(1) > 45:
            x = torch.cat([x[:, :45], self.drop(x[:, 45:])], 1)
        h = self.encoder(x, lag, edge)
        mu, l, u = self.natural(h).chunk(3, 1)
        q = bands(start + mu, l, u)
        m = action >= 0
        if m.any():
            q[m] = self.maint(h[m], action[m], start[m])
        return q, self.risk(h).flatten()


_LOCK = Lock()


def partition(x, n, seed):
    block = x.iloc[:n].spatial_block_1km_id
    strata = x.iloc[:n].data_subclass.eq(ds.C2).groupby(block).any()
    try:
        _, held = train_test_split(
            strata.index.to_numpy(), test_size=CFG["cal_fraction"], random_state=seed, stratify=strata
        )
    except ValueError:
        _, held = train_test_split(strata.index.to_numpy(), test_size=CFG["cal_fraction"], random_state=seed)
    # Never put the only observed treatment block entirely in calibration.
    held = set(held)
    for group in (strata[strata].index, strata[~strata].index):
        if len(group) and set(group) <= held:
            held.remove(group[0])
    if not held:
        held.add(strata.index[-1] if not strata.iloc[-1] else strata[~strata].index[-1])
    mask = block.isin(held).to_numpy()
    return np.flatnonzero(~mask), np.flatnonzero(mask), np.arange(n, len(x))


def origins(x, features, lag, parts):
    tr = parts[0]
    scaler = ds.FoldScaler().fit(features.iloc[tr])
    ls = ds.FoldScaler().fit(lag.iloc[tr, 2:])
    med = x.iloc[tr][ds.CORE].median().fillna(0.0)
    for ids in parts:
        g = x.iloc[ids]
        l = lag.iloc[ids]
        past = np.column_stack([l.has_lag1, l.has_lag2, ls.transform(l.iloc[:, 2:])])
        past[~l.has_lag1] = 0
        start = g[ds.CORE].fillna(med).to_numpy()
        yield tuple(
            torch.as_tensor(a, dtype=torch.float32, device=DEVICE)
            for a in (scaler.transform(features.iloc[ids]).clip(-8, 8), past.clip(-8, 8), start)
        )


def edges(g):
    e = ds.build_corridor_edges(g, CFG["neighbor_radius_m"])
    src, dst = e.src.to_numpy(), e.dst.to_numpy()
    offset = e.offset_m.to_numpy() / CFG["neighbor_radius_m"]
    cross = e.adjacent_lane.to_numpy().astype(float)
    w = np.exp(-abs(offset))
    den = np.bincount(src, w, minlength=len(g))
    w = w / den[src]
    geom = np.column_stack(
        [
            np.bincount(src, w * offset, minlength=len(g)),
            np.bincount(src, w * cross, minlength=len(g)),
            den > 0,
        ]
    )
    return src, dst, w[:, None].astype("float32"), geom.astype("float32")


def batches(n, graph, rng, size=1024):
    # Whole connected components, never truncate a message at a minibatch boundary.
    if graph is None:
        return [
            (torch.as_tensor(idx), None)
            for idx in np.array_split(rng.permutation(n), max(1, round(n / size)))
        ]
    src, dst, w, geom = graph
    count, label = connected_components(coo_matrix((w[:, 0], (src, dst)), shape=(n, n)), directed=False)
    perm = rng.permutation(count)
    lengths = np.bincount(label)[perm]
    binid = np.empty(count, int)
    binid[perm] = (lengths.cumsum() - lengths // 2) // size
    groups = binid[label]
    out = []
    rev = np.empty(n, int)
    for i in np.unique(groups):
        ids = np.flatnonzero(groups == i)
        rev[ids] = np.arange(len(ids))
        keep = groups[src] == i
        assert (groups[dst[keep]] == i).all()
        edge = tuple(map(torch.as_tensor, (rev[src[keep]], rev[dst[keep]], w[keep], geom[ids])))
        out.append((torch.as_tensor(ids), edge))
    return out


class Data:
    def __init__(self, g, origin, graph, train, seed):
        self.x, self.lag, self.start = origin
        self.a = torch.tensor(
            pd.Categorical(g.raw_measure_name, categories=list(ds.FAMILY)).codes, dtype=torch.long
        )
        self.z = torch.tensor(g.z_deg.fillna(0).to_numpy(), dtype=torch.float32)
        y = g[[k + "_end" for k in ds.CORE]].to_numpy()
        mask = np.isfinite(y) & g[ds.CORE].notna().to_numpy()
        mask[~ds.lane_rank(g).eq(1), 1:] = False
        self.mask = torch.tensor(mask)
        self.y = torch.tensor(np.nan_to_num(y), dtype=torch.float32)
        self.graph = edges(g) if graph else None
        self.rng = np.random.default_rng(seed)
        self.batch = batches(len(g), self.graph, self.rng, 1024 if train else 2048)

    def feed(self, idx, edge):
        return self.x[idx], self.lag[idx], edge, self.start[idx], self.a[idx]


class Loss:
    def __init__(self, tr, counts):
        m = tr.a < 0
        changes = tr.y - tr.start
        channels = [changes[m & tr.mask[:, k], k] for k in range(4)]
        self.sig = torch.stack([v.std() if len(v) > 1 else torch.tensor(1.0) for v in channels]).clamp_min(
            0.25
        )
        rate = tr.z[m].mean().clamp(0.001, 0.999)
        self.balance = torch.tensor([0.5 / (1 - rate), 0.5 / rate])
        inv = counts.float().clamp_min(1).rsqrt()
        self.tw = inv * counts.sum() / (inv * counts).sum().clamp_min(1)
        self.tw[counts == 0] = 1.0
        self.tau = torch.tensor(ds.TAU, dtype=torch.float32)

    def __call__(self, model, data, idx, q, logit):
        m = data.a[idx] >= 0
        err = (data.y[idx, :, None] - q) / self.sig[:, None]
        hub = F.smooth_l1_loss(err[:, :, 1], torch.zeros_like(err[:, :, 1]), reduction="none")
        pin = (self.tau * err + (-err).relu()).mean(2)
        mask = data.mask[idx]
        each = ((hub + 0.9 * pin) * mask).sum(1) / mask.sum(1).clamp_min(1)
        wt = torch.where(m, 2 * self.tw[data.a[idx]], 1.0)
        y = data.z[idx]
        risk = F.binary_cross_entropy_with_logits(logit, y, reduction="none") * self.balance[y.long()]
        return (each * wt + 0.4 * risk * (~m)).mean() + 0.002 * model.maint.offsets().square().sum()


@torch.no_grad()
def infer(model, data, loss=None):
    model.eval()
    q = torch.empty(len(data.a), 4, 3)
    p = torch.empty(len(data.a))
    total = 0.0
    attention = []
    for ix, e in data.batch:
        z, logit = model(*data.feed(ix, e))
        if loss:
            total += float(loss(model, data, ix, z, logit)) * len(ix)
        q[ix] = z
        p[ix] = logit.sigmoid()
        if hasattr(model.encoder, "widths"):
            attention.append(model.encoder.layers.layers[-1].attention)
    att = torch.cat(attention).mean(0).numpy() if attention else np.empty(0)
    return q.numpy().astype(float), p.numpy().astype(float), total / len(p), att


def cqr(cal, q, te, raw):
    result = raw.copy()
    audit = []
    for j, k in enumerate(ds.CORE):
        scores = np.column_stack([q[:, j, 0] - cal.y[:, j].numpy(), cal.y[:, j].numpy() - q[:, j, 2]])
        for is_maint in (False, True):
            mask = cal.mask[:, j].numpy() & ((cal.a.numpy() >= 0) == is_maint)
            n = int(mask.sum())
            if n < CFG["c2_min_cal_n"]:
                mask = cal.mask[:, j].numpy() & (cal.a.numpy() < 0)
            if not mask.any():
                continue
            rank = min(int(mask.sum()), int(np.ceil((1 + CFG["cqr_nominal"]) / 2 * (mask.sum() + 1))))
            lo, hi = np.partition(scores[mask], rank - 1, axis=0)[rank - 1]
            ix = (te.a.numpy() >= 0) == is_maint
            result[ix, j, 0] = np.clip(raw[ix, j, 0] - lo, 0, raw[ix, j, 1])
            result[ix, j, 2] = np.clip(raw[ix, j, 2] + hi, raw[ix, j, 1], 100)
            audit.append([k, "C2" if is_maint else "C1A", n, int(mask.sum()), rank, float(lo), float(hi)])
    return result, audit


def _fit(X, n, lag, seed, limit, graph):
    torch.set_num_threads(1)
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(seed)
    parts = partition(X, n, seed)
    xx = ds.extract_features(X, CFG["hybrid_feature_set"])
    tr, cal, te = [
        Data(X.iloc[ids], origin, graph, j == 0, seed)
        for j, (ids, origin) in enumerate(zip(parts, origins(X, xx, lag, parts)))
    ]
    counts = torch.bincount(tr.a[tr.a >= 0], minlength=4)
    model = Dual(N4_Phys_ST_Net if graph else N2_Phys_FT_Transformer, list(xx), PARENTS, counts).to(DEVICE)
    loss = Loss(tr, counts)
    opt = torch.optim.AdamW(
        model.parameters(),
        lr=0.003 if graph else 0.0018,
        weight_decay=0.001,
        foreach=True,
    )
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=limit, eta_min=0.00008)
    best = np.inf
    anchor = np.inf
    anchor_epoch = 0
    for epoch in range(1, limit + 1):
        model.train()
        if not graph:
            tr.batch = batches(len(tr.a), None, tr.rng)
        for b in tr.rng.permutation(len(tr.batch)):
            ix, e = tr.batch[b]
            opt.zero_grad(set_to_none=True)
            q, p = model(*tr.feed(ix, e))
            cost = loss(model, tr, ix, q, p)
            cost.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
        _, _, val, _ = infer(model, cal, loss)
        if not np.isfinite(val):
            raise ArithmeticError("Non-finite validation loss")
        if val < best:
            best = val
            state = copy.deepcopy(model.state_dict())
        if epoch == 1 or val < anchor * 0.997:
            anchor = val
            anchor_epoch = epoch
        schedule.step()
        if epoch - anchor_epoch >= CFG["patience"]:
            break
    model.load_state_dict(state)
    raw, p, _, _ = infer(model, te)
    adjusted, _ = cqr(cal, infer(model, cal)[0], te, raw)
    return adjusted, p


def _worker(*args):
    with threadpool_limits(limits=1):
        return _fit(*args)


def fit_hybrid(train, current, panel, *, scenario_treatment=None, seeds=None, epochs=None):
    """Only materialize the scenario's encoder. Both encoders learn the dual objective."""
    seeds = tuple(CFG["seeds"] if seeds is None else seeds)
    limit = CFG["epochs"] if epochs is None else epochs
    if not seeds or limit < 1:
        raise ValueError("Supply seeds and positive epochs")
    available = train.data_subclass.eq(ds.C2).sum() >= CFG["min_c2_samples"]
    if scenario_treatment is not None and (not available or scenario_treatment not in ds.FAMILY):
        raise ValueError("scenario_treatment requires a supported C2 maintenance head")
    if not available:
        train = train[train.data_subclass.eq(ds.C1A)]
    x = pd.concat([train, current.assign(raw_measure_name=scenario_treatment)], ignore_index=True)
    lag = ds.build_causal_lags(panel)
    lag.index = pd.MultiIndex.from_frame(panel[ds.KEY])
    lag = lag.reindex(pd.MultiIndex.from_frame(x[ds.KEY])).reset_index(drop=True)
    tasks = [(x, len(train), lag, seed, limit, scenario_treatment is None) for seed in seeds]
    if len(train) >= 5000 and len(seeds) > 1:
        results = Parallel(n_jobs=min(3, len(seeds)), backend="loky", max_nbytes=None)(
            delayed(_worker)(*task) for task in tasks
        )
    else:
        with _LOCK, torch.random.fork_rng(devices=[]):
            previous_threads = torch.get_num_threads()
            deterministic = torch.are_deterministic_algorithms_enabled()
            warn_only = torch.is_deterministic_algorithms_warn_only_enabled()
            try:
                results = [_worker(*task) for task in tasks]
            finally:
                torch.use_deterministic_algorithms(deterministic, warn_only=warn_only)
                torch.set_num_threads(previous_threads)
    q, p = zip(*results)
    core = np.mean(q, axis=0)
    branch = train[train.data_subclass.eq(ds.C2) == (scenario_treatment is not None)]
    for j, k in enumerate(ds.CORE):
        if not (branch[k].notna() & branch[k + "_end"].notna()).any():
            core[:, j] = np.nan
    out = ds.prediction_frame(current, core, np.mean(p, axis=0))
    out.attrs["maint_head_available"] = bool(available)
    return out
