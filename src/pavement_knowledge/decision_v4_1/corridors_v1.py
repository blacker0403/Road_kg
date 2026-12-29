"""Physical lane chains and ordered change points for bottom-up regional screening.

A statistical boundary never by itself forces a second mobilization or relaxes
the underlying per-lane-metre target. Only engineering boundaries split offers.
"""
from hashlib import sha256
from itertools import groupby
import json

import numpy as np


def engineering_key(unit):
    isolated = (unit.quarantined or unit.is_special or unit.interval_conflict or unit.structure_thickness_conflict
                or not unit.direction or not unit.lane or unit.pci_t is None)
    return (unit.route_id, unit.management_unit, unit.route_name or "", unit.direction or "", unit.lane or "",
            unit.pavement_type, unit.highway_grade, unit.structure_category or "", unit.score_version or "",
            unit.segment_id if isolated else "")


def _segments(indices, units, scores):
    """Penalised SSE on ordered component-derived trajectories with length weights."""
    n = len(indices)
    if n <= 1:
        return [indices]
    a = np.asarray([scores[i] for i in indices],dtype=float)
    if not np.isfinite(a).all():
        return [indices]
    if np.allclose(a,a[0],rtol=0.,atol=1e-10):
        return [indices]
    weights = np.array([units[i].length_m for i in indices],dtype=float)
    weights /= weights.mean()
    # Robust noise estimate from adjacent first differences for a BIC-style penalty.
    d = np.diff(a,axis=0)
    sigma = np.median(np.abs(d-np.median(d,axis=0)),axis=0)/(.67448975*np.sqrt(2.))
    penalty = max(float(sigma@sigma),np.finfo(float).eps)*np.log1p(n)
    a -= a.mean(axis=0)
    mass = np.r_[0.,np.cumsum(weights)]
    sum_x = np.vstack([np.zeros(a.shape[1]), np.cumsum(a*weights[:,None],axis=0)])
    sum_xx = np.r_[0.,np.cumsum(weights*(a*a).sum(axis=1))]
    best, previous = np.full(n+1,np.inf), np.zeros(n+1,dtype=int)
    best[0] = -penalty
    # A start with cost already above the optimum plus the split penalty is dominated.
    starts = np.array([0],dtype=int)
    for end in range(1,n+1):
        sums = sum_x[end]-sum_x[starts]
        residual = sum_xx[end]-sum_xx[starts] - np.einsum("ij,ij->i",sums,sums)/(mass[end]-mass[starts])
        scores_here = best[starts]+np.maximum(residual,0.)
        pick = np.argmin(scores_here)
        previous[end],best[end] = starts[pick],scores_here[pick]+penalty
        starts = np.r_[starts[scores_here<=best[end]+1e-10],end]
    out, end = [],n
    while end:
        start = int(previous[end])
        out.append(indices[start:end])
        end = start
    return out[::-1]


def partition(units, scores):
    def key(i):
        return engineering_key(units[i]),tuple(v is not None for v in scores[i])
    order = sorted(range(len(units)),key=lambda i:(key(i),units[i].start_m,units[i].end_m,units[i].segment_id))
    result = []
    for _, group in groupby(order,key=key):
        chain = []
        for i in group:
            if chain and abs(units[chain[-1]].end_m-units[i].start_m)>1e-7:
                result.extend(_segments(chain,units,scores))
                chain = []
            chain.append(i)
        if chain:
            result.extend(_segments(chain,units,scores))
    return result


def annotate(units, rows, scores):
    sections = partition(units,scores)
    for section in sections:
        first,last = units[section[0]],units[section[-1]]
        key = [engineering_key(first), first.start_m, last.end_m, first.segment_id, last.segment_id]
        section_id = "HS-"+sha256(json.dumps(key,ensure_ascii=False).encode()).hexdigest()[:16]
        for i in section:
            rows[i]["homogeneous_section_id"] = section_id
    return dict(ordered_segments=len(sections), units=len(units), algorithm="ordered_length_weighted_sse_v1",
                hard_chains=len({engineering_key(u) for u in units}), aggregation_only=True)

