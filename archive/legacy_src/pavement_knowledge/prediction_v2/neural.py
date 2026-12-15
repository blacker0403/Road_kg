"""Deterministic short-history multi-task residual network and nested K3/K4 interventions."""
import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.nn import functional as F

from pavement_knowledge.prediction.normative import PQI_WEIGHTS
from . import CFG
from .models_v2 import Features, MAIN, STAGES, SUBINDICES, point_frame, values, no_current_maintenance_evidence

NEURAL = ["KGSTMTNv2-Base", "KGSTMTNv2+K3a", "KGSTMTNv2+K3ab", "KGSTMTNv2+K3abc", "KGSTMTNv2+K3abc+K4"]


class KGSTMTNv2(nn.Module):
    def __init__(self, inputs, k4):
        super().__init__()
        width = CFG["neural"]["width"]
        self.k4 = k4
        self.temporal = nn.Linear(30, 16)
        self.lanes = nn.Embedding(7, 4)
        self.shared = nn.Sequential(nn.Linear(inputs+20, width), nn.SiLU(), nn.Linear(width, width), nn.SiLU())
        self.head = nn.Linear(width, 5)
        self.adapter = nn.Linear(width, 2)

    def forward(self, x, history, lane, fallback, short):
        # Dense lookup avoids unordered embedding-gradient accumulation on MPS.
        lane_embedding = F.one_hot(lane, num_classes=7).to(x.dtype) @ self.lanes.weight
        h = self.shared(torch.cat((x, self.temporal(history).tanh(), lane_embedding), 1))
        delta = self.head(h)
        if self.k4:
            a = self.adapter(h)
            correction = torch.where(short, a[:, 0], a[:, 1]) * fallback
            delta = torch.cat(((delta[:, 0]+correction)[:, None], delta[:, 1:]), 1)
        return delta


def tensors(rows, features, k4, fit=False):
    x = features.transform(rows, fit).copy()
    fallback = rows.input_mode.eq("pci_fallback").to_numpy()
    history = rows[[f"{i}_{s}" for s in ("t_minus_2", "t_minus_1", "t") for i in SUBINDICES]].to_numpy(float, copy=True)
    if not k4:
        history[np.ix_(fallback, np.arange(15) % 5 != 0)] = np.nan
        aux = [n.startswith(("rqi_", "rdi_", "pbi_", "sri_", "pqi_")) for n in features.names]
        x[np.ix_(fallback, aux)] = np.nan
    if fit:
        finite = np.isfinite(x)
        count = finite.sum(axis=0).clip(1)
        features.mean = np.nansum(x, axis=0)/count
        features.std = np.sqrt(np.nansum((x-features.mean)**2, axis=0)/count).clip(1e-4)
    x = np.column_stack((np.nan_to_num((x-features.mean)/features.std).clip(-6, 6), np.isfinite(x)))
    hist = np.column_stack((np.nan_to_num((history-95)/5), np.isfinite(history)))
    lanes = rows.lane_code.map({c: j+1 for j, c in enumerate("ABCDEF")}).fillna(0)
    return (torch.tensor(x, dtype=torch.float32), torch.tensor(hist, dtype=torch.float32),
            torch.tensor(lanes.to_numpy(), dtype=torch.long), torch.tensor(fallback),
            torch.tensor(rows.history_length_years.eq(1).to_numpy()))


def parity_probe(train, score):
    """Prefer score rows, borrowing historical cold starts when an origin has none."""
    parts = []
    for mode in ("full_5", "pci_fallback"):
        for short in (True, False):
            for rows in (score, train):
                mask = rows.input_mode.eq(mode) & rows.history_length_years.eq(1).eq(short)
                if short:
                    mask &= rows.cold_start_no_prev_pci
                idx = np.flatnonzero(mask)
                if len(idx):
                    parts.append(rows.iloc[idx[np.linspace(0, len(idx)-1, min(32, len(idx)), dtype=int)]])
                    break
            else:
                raise ValueError(f"Missing parity stratum: {mode}, short={short}")
    return pd.concat(parts, ignore_index=True)


def check_parity(device_pred, cpu_pred):
    if not (np.isfinite(device_pred).all() and np.isfinite(cpu_pred).all()):
        raise ValueError("Non-finite neural probe output")
    diff = float(np.max(np.abs(device_pred-cpu_pred)))
    if diff > 1e-3:
        raise ValueError(f"Neural probe device mismatch: {diff}")
    return diff


def train_neural(train, score, stage, device):
    settings = CFG["neural"]
    torch.manual_seed(CFG["seed"])
    rng = np.random.default_rng(CFG["seed"])
    features = Features(STAGES[MAIN])
    inputs = tensors(train, features, stage == 4, fit=True)
    net = KGSTMTNv2(inputs[0].shape[1], stage == 4).to(device)
    optim = torch.optim.AdamW(net.parameters(), lr=settings["learning_rate"], foreach=False)
    base, y = np.array([values(train, i) for i in SUBINDICES]).transpose(1, 2, 0)
    valid = np.isfinite(base+y)
    valid[:, 1:] &= train.input_mode.eq("full_5").to_numpy()[:, None]
    pqi = train.target_pqi_t1.to_numpy(float)
    quiet = no_current_maintenance_evidence(train)
    labels = [np.nan_to_num(base), np.nan_to_num(y), valid, np.nan_to_num(pqi),
              np.isfinite(pqi) & valid.all(axis=1), quiet]
    arrays = [a.to(device) for a in inputs] + [torch.tensor(a, dtype=torch.float32, device=device) for a in labels]
    weights = torch.tensor(list(PQI_WEIGHTS.values()), device=device)
    thresholds = torch.tensor([[60., 70., 80., 92.]] + [[60., 70., 80., 90.]]*4, device=device)
    for _ in range(settings["epochs"]):
        for idx in np.array_split(rng.permutation(len(train)), int(np.ceil(len(train)/settings["batch_size"]))):
            pos = torch.tensor(idx, device=device)
            batch = [a.index_select(0, pos) for a in arrays]
            delta = net(*batch[:5])
            current, obs, mask, target_pqi, full, calm = batch[5:]
            point = (current+delta).clamp(0, 100)
            loss = (F.smooth_l1_loss(delta, obs-current, reduction="none")*mask).sum()/mask.sum()
            if stage >= 1:
                err = F.smooth_l1_loss(point @ weights, target_pqi, reduction="none")
                loss = loss + 0.25*(err*full).sum()/full.sum().clamp_min(1)
            if stage >= 2:
                dist = obs.unsqueeze(-1)-thresholds
                signed = (point.unsqueeze(-1)-thresholds)*torch.where(dist >= 0, 1., -1.)
                w = (-dist.abs()/3).exp()*mask.unsqueeze(-1)
                loss = loss + 0.08*(F.softplus((0.4-signed)/0.35)*0.35*w).sum()/w.sum().clamp_min(1)
            if stage >= 3:
                eligible = calm[:, None]*mask
                loss = loss + 0.12*((delta-0.25).relu().square()*eligible).sum()/eligible.sum().clamp_min(1)
            optim.zero_grad()
            loss.backward()
            optim.step()
    net.eval()
    with torch.no_grad():
        test = tensors(score, features, stage == 4)
        probe = tensors(parity_probe(train, score), features, stage == 4)
        expected = net(*(a.to(device) for a in probe)).cpu().numpy()
        net.cpu()
        parity = check_parity(expected, net(*probe).numpy())
        pred = net(*test)
        if not torch.isfinite(pred).all():
            raise ValueError("Non-finite CPU forecast")
    estimates = {i: np.clip(score[i+"_t"].to_numpy(float)+pred[:, j].numpy(), 0, 100)
                 for j, i in enumerate(SUBINDICES)}
    return point_frame(score, estimates), net, features, parity
