"""Exp-K3a. One frozen V4 graph per question, with and without Direct-E protection."""
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import numpy as np

from pavement_knowledge.core.hashing import digest, sha256
from pavement_knowledge.core.io import encode, write_csv, write_json
from pavement_knowledge.core.rules_eval import OfflineEvaluatorV3, POOL_SHA256, apply_corrections, registry_v4
from pavement_knowledge.knowledge_v4_1 import load_config as load_v41
from pavement_knowledge.knowledge_v4_1.pcst_packer import _greedy, _requests, _score, anchor, pack_pcst, pack_result

from . import ROOT

METHODS = ("Direct-E", "Greedy-v4", "PCST-Unconstrained", "PCST-Monotonic")
OUT = ROOT / "results/research/knowledge_v4_2"
STEM = "exp_k3a_pcst_fair_ablation"
SEED, PERMUTATIONS, BOOTSTRAPS = 42, 10_000, 2_000


def _pack(e, d, cfg):
    """Match pack_result's roots, arcs and prize model. No required groups enter packing."""
    if any(r["status"] != "ok" or r["cloud_calls"] or r["evidence"]["dropped_due_to_budget"] for r in (e, d)):
        raise ValueError("Incomplete offline candidate replay")
    direct = _greedy(e["evidence"]["cards"], cfg["char_budget"])
    cards = d["evidence"]["cards"]
    clauses = {c["clause_id"]: c["id"] for c in cards if c["kind"] == "normative_clause"}
    seeds = {c["clause_id"] for c in d["clauses"]}
    roots = [c["id"] for c in cards if c["kind"] != "normative_clause" or c["clause_id"] in seeds]
    arcs = [(clauses[a["from_clause_id"]], clauses[a["to_clause_id"]]) for a in d["graph"]["edges"]]
    greedy = _greedy(cards, cfg["char_budget"])
    free = pack_pcst(cards, arcs, roots, cfg, protected=())
    monotonic = pack_result(d, direct, cfg)
    return (dict(cards=direct), dict(cards=greedy), free, monotonic)


def _exact_p(deltas):
    """Exact distribution of the signed hit sum. Ties cancel from both counts."""
    counts = Counter({0: 1})
    for delta in deltas:
        if delta:
            updated = Counter()
            for total, n in counts.items():
                updated[total + int(delta)] += n
                updated[total - int(delta)] += n
            counts = updated
    observed = abs(sum(deltas))
    return sum(n for total, n in counts.items() if abs(total) >= observed) / sum(counts.values())


def _summarize(rows, controls):
    """Paired swaps and bootstrap samples always move all groups of a question together."""
    grouped = {m: sorted((r for r in rows if r["method"] == m), key=lambda r: r["query_id"]) for m in METHODS}
    index = [(r["query_id"], r["required_count"]) for r in grouped[METHODS[0]]]
    if len({q for q, _ in index}) != len(index) or any(
            [(r["query_id"], r["required_count"]) for r in arm] != index for arm in grouped.values()):
        raise ValueError("Unpaired PCST questions")
    required = np.array([n for _, n in index])
    n = len(index)
    signs = 2*np.random.default_rng(SEED).integers(0, 2, size=(PERMUTATIONS, n)) - 1
    samples = np.random.default_rng(SEED).integers(n, size=(BOOTSTRAPS, n))
    methods, hits, contrasts = {}, {}, []
    for name, arm in grouped.items():
        hits[name] = np.array([r["hits"] for r in arm])
        total = int(hits[name].sum())
        chars = sum(r["used_chars"] for r in arm)
        methods[name] = dict(hits=total, recall=total/int(required.sum()),
                             lost_vs_E=sum(len(r["lost_vs_E"]) for r in arm),
                             gained_vs_E=sum(len(r["gained_vs_E"]) for r in arm),
                             max_chars=max(r["used_chars"] for r in arm), total_chars=chars,
                             anchors_per_1k=1000*sum(r["anchors"] for r in arm)/chars,
                             required_per_1k=1000*total/chars)
    for ref, name in combinations(METHODS, 2):
        d = hits[name] - hits[ref]
        observed = int(d.sum())
        extreme = int(np.count_nonzero(np.abs(signs @ d) >= abs(observed)))
        boot = d[samples].sum(axis=1)
        contrasts.append(dict(reference=ref, method=name, delta_hits=observed,
                              delta_recall=observed/int(required.sum()), paired_p_value=(extreme+1)/(PERMUTATIONS+1),
                              exact_p_value=_exact_p(d), delta_hits_ci95=np.percentile(boot, [2.5, 97.5]).tolist(),
                              delta_recall_ci95=np.percentile(boot/required[samples].sum(axis=1), [2.5, 97.5]).tolist()))
    return dict(questions=n, required_count=int(required.sum()), zero_target_controls=len(controls),
                control_ids=controls, methods=methods, contrasts=contrasts)


def run_pcst_ablation():
    """Return scored per-question rows and a JSON-compatible report without writing files."""
    cfg = load_v41()["pcst"]
    engine = OfflineEvaluatorV3()  # Verifies the frozen pool digest before decoding.
    requests = list(_requests(engine, cfg))
    apply_corrections(engine, registry_v4())
    records, controls = [], defaultdict(list)
    for split, qid, request, groups in requests:
        if not groups:
            controls[split].append(qid)
            continue
        e, d = (engine.execute(request, method=m) for m in ("E", "D"))
        packed = _pack(e, d, cfg)
        direct = _score(packed[0]["cards"], groups)
        required = {"|".join(sorted(g)) for g in groups}
        for method, result in zip(METHODS, packed, strict=True):
            pool = e if method == METHODS[0] else d
            candidates = pool["evidence"]["cards"]
            cards = result["cards"]
            available, delivered = _score(candidates, groups), _score(cards, groups)
            used = sum(len(c["text"]) for c in cards)
            case = sum(len(c["text"]) for c in cards if c["kind"] == "historical_case")
            anchors = {anchor(c) for c in cards if c["kind"] != "missingness"} - {None}
            records.append(dict(split=split, query_id=qid, method=method, char_budget=cfg["char_budget"],
                                used_chars=used, case_chars=case, anchors=len(anchors), required_count=len(required),
                                hits=len(delivered), recall=len(delivered)/len(required), delivered_required=sorted(delivered),
                                lost_vs_E=sorted(direct-delivered), gained_vs_E=sorted(delivered-direct),
                                not_retrieved=sorted(required-available), lost_to_budget=sorted(available-delivered),
                                selected_ids=[c["id"] for c in cards], selected_edges=result.get("selected_edges", []),
                                candidate_pool_sha256=digest(encode([candidates, pool["graph"]["edges"]]))))
    splits = {split: _summarize([r for r in records if r["split"] == split], controls[split])
              for split in sorted({s for s, *_ in requests})}
    report = dict(experiment="Exp-K3a", pool_sha256=POOL_SHA256, char_budget=cfg["char_budget"],
                  max_case_char_ratio=cfg["max_case_char_ratio"], seed=SEED, permutations=PERMUTATIONS,
                  bootstraps=BOOTSTRAPS, splits=splits,
                  inference="Method minus reference. Two-sided whole-question sign swaps, unadjusted. "
                            "paired_p_value uses Monte Carlo with plus-one correction. exact_p_value counts all signs. "
                            "Paired percentile intervals resample whole questions and recompute micro recall.",
                  scope="Required evidence delivery only. Monotonic preservation of direct anchors is a constraint.")
    return records, report


def write_results(out=OUT):
    records, report = run_pcst_ablation()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"{STEM}.csv"
    write_csv(csv_path, records)
    report["csv_sha256"] = sha256(csv_path)
    write_json(out / f"{STEM}.json", report)
    return report


if __name__ == "__main__":
    print(encode(write_results()))
