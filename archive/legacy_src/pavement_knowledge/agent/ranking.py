"""Prior review and group-scoped MRI (JTG/T 5310—2026, 6.3 and Appendix D)."""

from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

from .economics import number, weights
from .tools import Rejected, digest


def _scale(value, low, high, direction):
    if direction == "higher":
        return 100 * (value-low)/(high-low)
    if direction == "lower":
        return 100 * (high-value)/(high-low)
    raise Rejected("invalid_factor_direction")


def _rank(rows, policy):
    results = {p["project_id"]: dict(parts={}, mri=None, rank=None, tied=False,
                                      priority=p.get("priority")) for p in rows}
    if not policy or not policy.get("evidence"):
        return dict(gaps=["approved_ranking_basis_required"], projects=results)
    factors = policy["factors"]
    w = weights({k: f["weight"] for k, f in factors.items()})
    gaps = []
    if len(rows) == 1:
        gaps.append("single_candidate")
    if any(p.get("priority") not in ("priority", "normal") for p in rows):
        gaps.append("priority_review_required")
    scores = {pid: Decimal(0) for pid in results}
    for name, factor in factors.items():
        direction = factor["direction"]
        if direction not in ("higher", "lower", "points"):
            raise Rejected("invalid_factor_direction")
        vals = {p["project_id"]: p["factors"].get(name) for p in rows}
        known = {k: number(x) for k, x in vals.items() if x is not None}
        lo, hi = min(known.values(), default=None), max(known.values(), default=None)
        missing = len(known) != len(rows)
        constant = lo == hi and not missing
        if missing:
            gaps.append("missing:" + name)
        if constant and factor.get("constant_score") is None:
            gaps.append("zero_range:" + name)
        for pid, raw in vals.items():
            score = None
            if not missing:
                if constant:
                    if factor.get("constant_score") is not None:
                        score = number(factor["constant_score"])
                elif direction == "points":
                    score = known[pid]
                else:
                    score = _scale(known[pid], lo, hi, direction)
            if score is not None:
                if not 0 <= score <= 100:
                    raise Rejected("invalid_factor_score")
                scores[pid] += score * w[name]
            results[pid]["parts"][name] = dict(
                raw=raw, direction=direction, low=str(lo) if lo is not None else None,
                high=str(hi) if hi is not None else None, weight=str(w[name]),
                score=str(score) if score is not None else None,
                contribution=str(score*w[name]) if score is not None else None)
    if not gaps:
        # Use unrounded scores. Ties are shared places, never decided by ID.
        keys = {pid: (v["priority"] != "priority", -scores[pid]) for pid, v in results.items()}
        freq = Counter(keys.values())
        ranks, i = {}, 1
        for key in sorted(freq):
            ranks[key], i = i, i + freq[key]
        for pid, row in results.items():
            row.update(mri=str(scores[pid]), rank=ranks[keys[pid]], tied=freq[keys[pid]] > 1)
    return dict(gaps=gaps, projects=results)


def rank_groups(projects, policies, previous=None):
    """Recompute the entire affected year/pool. Prior results are private host state."""
    groups = defaultdict(list)
    for p in projects:
        if not p.get("pool") or type(p.get("year")) is not int:
            raise Rejected("comparison_scope_required")
        groups[p["year"], p["pool"]].append(p)
    output = {}
    for group, rows in groups.items():
        rows.sort(key=lambda p: p["project_id"])
        if len({p["project_id"] for p in rows}) != len(rows):
            raise Rejected("duplicate_project")
        policy = policies.get(group)
        version = digest([rows, policy])
        old = (previous or {}).get(group)
        if old and old["group_hash"] == version:
            output[group] = old
        else:
            output[group] = dict(group_hash=version, year=group[0], pool=group[1],
                                 evidence=(policy or {}).get("evidence"), **_rank(rows, policy))
    return output


def _tenth(x):
    return x.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def appendix_d(example):
    """Example-only transforms from D.4.3. Show both precisions to explain Table D.4.4."""
    rows = example["rows"]
    boundary = number(example["pqi_boundary"])
    grade_scores, life = example["grade_scores"], example["design_years"]
    w = weights(example["weights"])
    pmax = max(number(r[1]) for r in rows)
    traffic = [number(r[2]) for r in rows]
    age = [min(Decimal(1), number(r[4])/life[r[3]]) * 100 for r in rows]
    output = []
    for i, (pid, pqi, aadt, grade, years, published, position) in enumerate(rows):
        parts = dict(pqi=Decimal(100) if pqi < boundary else _scale(number(pqi), boundary, pmax, "lower"),
                     aadt=_scale(traffic[i], min(traffic), max(traffic), "higher"),
                     grade=number(grade_scores[grade]),
                     age_ratio=_scale(age[i], min(age), max(age), "higher"))
        exact = sum(w[k]*x for k, x in parts.items())
        shown = sum(w[k]*_tenth(x) for k, x in parts.items())
        output.append(dict(id=pid, pqi=pqi, aadt=aadt, grade=grade, age=years,
                           parts={k: str(_tenth(v)) for k, v in parts.items()},
                           full_precision=str(exact), rounded_once=str(_tenth(exact)),
                           from_displayed_parts=str(_tenth(shown)), table=published, table_rank=position))
    output.sort(key=lambda r: -number(r["full_precision"]))
    for rank, r in enumerate(output, 1):
        if rank != r["table_rank"] or number(r["from_displayed_parts"]) != number(r["table"]):
            raise Rejected("appendix_d_replay_mismatch")
    return dict(kind="standard_example_only", inputs=example, results=output)
