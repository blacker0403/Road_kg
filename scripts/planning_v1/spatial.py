"""Buffered kilometre-block validation and a joint Yunluo holdout, independent of deployment."""
from argparse import ArgumentParser
from functools import partial
from pathlib import Path
import json
import os

import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_4 import CFG
from pavement_knowledge.prediction_v3_4.planning_v1 import fit_pair, measure
from scripts.planning_v1.folds import read_project, scored
from scripts.planning_v1.validation import resample, EXPLORATORY_YEAR


def split_blocks(data, fold):
    """Every direction/lane of a kilometre stays together. Input spans are half-open."""
    if fold not in range(5):
        raise ValueError("空间折编号应为 0 至 4。")
    first = np.floor(data.start_m / 1000)
    last = np.ceil(data.end_m / 1000) - 1
    valid = first.eq(last) & data.end_m.gt(data.start_m)
    distance = (first-fold) % 5
    test = valid & distance.eq(0)
    train = valid & distance.isin([2, 3])
    held = pd.MultiIndex.from_frame(data.loc[test, ["route_id", "segment_id"]])
    train &= ~pd.MultiIndex.from_frame(data[["route_id", "segment_id"]]).isin(held)
    return data.loc[train], data.loc[test], dict(
        kind="buffered_km", fold=fold, buffer_m=1000, cross_block_rows=int((~valid).sum()),
        held_rows=int(test.sum()), buffer_or_shared_rows=int((valid & ~train & ~test).sum()),
        training_rows=int(train.sum()))


def split_yunluo(data):
    routes = ["G2518", "S51"]
    test = data.route_id.isin(routes)
    return data.loc[~test], data.loc[test], dict(kind="joint_yunluo", routes=routes,
        training_rows=int((~test).sum()), held_rows=int(test.sum()))


def summary(subset):
    d = subset.dropna(subset=["base", "observed", "annual", "long", "raw"])
    if d.empty:
        return dict(matched_m=0., reason="no_paired_outcome")
    return dict(matched_m=float(d.length_m.sum()), models={
        "long":measure(d, d.long), "annual":measure(d, d.annual, probability=d.raw)},
        bootstrap=resample(d, d.annual))


def run(folder, out):
    manager, pid, adapter = read_project(folder)
    source = adapter._v34_eligible_panel(manager.units(pid, history=True))
    available = sorted(int(y) for y in source.as_of_year.unique())
    results = []
    for origin in available[1:-1]:
        if origin + 1 >= EXPLORATORY_YEAR:
            continue
        pooled = []
        for label, fn in [(str(i), partial(split_blocks, fold=i)) for i in range(5)] + [("joint",split_yunluo)]:
            print(origin, label, flush=True)
            fit = fit_pair(source, origin, validation_split=fn, horizon=1)
            sub = scored(fit, source, origin)
            if label == "joint":
                if set(fit.audit["training_routes"]).intersection(fit.audit["spatial_partition"]["routes"]):
                    raise ValueError("云罗进入训练。")
            else:
                pooled.append(sub)
            results.append(dict(origin=origin, fold=label, audit=fit.audit, **summary(sub)))
        block = pd.concat(pooled,ignore_index=True)
        if block.duplicated(["route_id","segment_id","origin"]).any():
            raise ValueError("同一空间单元在折间重复计量。")
        results.append(dict(origin=origin, fold="buffered_combined",**summary(block)))
    with out.open("x") as stream:
        json.dump(dict(seed=CFG["seed"], project_version=adapter.data_version, results=results),
                  stream, indent=2, allow_nan=False, ensure_ascii=False)


if __name__ == "__main__":
    os.umask(0o077)
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.folder, args.out)

