import csv
import hashlib
import json
import os
import random
import secrets
from collections import defaultdict
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from ..agent_v6.evidence_graph import EmbeddedKnowledgeGraph
from ..agent_v6.knowledge_index import _standards
from ..agent_v6.unified_project import ROAD, UnifiedProjectManager
from ..core.hashing import sha256
from . import RESEARCH
from .eval_k2_normative import GREEDY, PCST, RERANK, STRATA, load_suite, pack
from .schemas import Continuity
from .stats import SEED

FILES = (
    "exp_k1_plus.json",
    "exp_k2_plus.json",
    "exp_k3a_pcst_fair_ablation.json",
    "exp_k3b_corpus_retrieval.json",
    "network_age_condition_profile.csv",
)
EXPECTED = {"pqi_rows": 60346, "latest_units": 14824, "h1_blocked": 654, "bridge": 1425, "tunnel": 574}


def seed_panel():
    with TemporaryDirectory() as tmp:
        manager = UnifiedProjectManager(Path(tmp).resolve())
        panel = manager.units(ROAD, history=True)
        latest = manager.units(ROAD)
    return {
        "pqi_rows": len(panel),
        "latest_units": len(latest),
        "h1_blocked": int(panel.quality_blocked.sum()),
        "bridge": int(latest.structure_category.eq("bridge").sum()),
        "tunnel": int(latest.structure_category.eq("tunnel").sum()),
        "structure_unmatched": int(latest.structure_category.isna().sum()),
        "latest_year": int(latest.as_of_year.max()),
    }


def _private_new(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)


def blind_pack(out, providers, normative=None):
    folder = Path(out) / "blind_pack_v4_3"
    rng = random.Random(SEED)
    suite = load_suite()
    selected = [q for q in suite if q["stratum"] == STRATA[2]]
    implicit = defaultdict(list)
    for q in suite:
        if q["stratum"] == STRATA[1]:
            implicit[q["standard_code"]].append(q)
    # Sample distinct standards before choosing one implicit question from each.
    selected.extend(rng.choice(implicit[code]) for code in rng.sample(sorted(implicit), 4))
    rng.shuffle(selected)
    evidence = (
        {}
        if normative is None
        else {
            (r["query_id"], r["arm"]): r["packed_ids"]
            for r in normative.tables["packing"]
            if r["track"] == "end_to_end"
        }
    )
    corpus = _standards("v4_3")
    graph = EmbeddedKnowledgeGraph(corpus)
    index = providers.index("v4_3", pcst=True)

    def render(keys):
        cards = [corpus._anchor(k) for k in keys]
        return "\n\n".join(f"{c['standard']} {c['clause_number']}\n{c['text']}" for c in cards)

    secret, rows = {}, []
    side_rng = secrets.SystemRandom()
    for i, q in enumerate(selected, 1):
        qid = q["query_id"]
        arms = [PCST, RERANK]
        side_rng.shuffle(arms)
        if normative is None:
            hits = index.lookup_normative_clauses(q["query"], top_k=3, expand_edges=False)
            if hits.issues or not hits.metrics["reranked_count"]:
                raise RuntimeError(qid)
            for arm in arms:
                evidence[qid, arm] = pack(graph, [r["clause_id"] for r in hits.rows], arm)[0]
        pair = f"PAIR-{i:02}"
        secret[pair] = {"query_id": qid, "A": arms[0], "B": arms[1]}
        a, b = [render(evidence[qid, arm]) for arm in arms]
        if not a or not b:
            raise ValueError("Empty blind comparison")
        rows.append(
            {
                "pair_id": pair,
                "question": q["query"],
                "evidence_A": a,
                "evidence_B": b,
                "score_A": "",
                "score_B": "",
                "preference": "",
                "comments": "",
            }
        )
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    data = buffer.getvalue()
    leaked = [arm for arm in (PCST, GREEDY, RERANK, "PCST", "greedy") if arm in data]
    filled = sum(bool(r[k]) for r in rows for k in ("score_A", "score_B", "preference", "comments"))
    if leaked or filled:
        raise ValueError("Invalid blind worksheet")
    folder.mkdir(mode=0o700)
    reviewer = folder / "reviewer"
    reviewer.mkdir(mode=0o700)
    encoded = json.dumps(secret, sort_keys=True).encode()
    _private_new(folder / "mapping.json", encoded)
    _private_new(reviewer / "worksheet.csv", data.encode("utf-8-sig"))
    differing = sum(r["evidence_A"] != r["evidence_B"] for r in rows)
    return {
        "pairs": len(rows),
        "mapping_sha256": hashlib.sha256(encoded).hexdigest(),
        "per_stratum": {s: sum(q["stratum"] == s for q in selected) for s in STRATA[1:3]},
        "filled": filled,
        "method_leaks": len(leaked),
        "differing_evidence": differing,
        "identical_evidence": len(rows) - differing,
        "worksheet": "blind_pack_v4_3/reviewer/worksheet.csv",
    }


def run(providers, out, skip_blind_pack=False, normative=None):
    result = Continuity()
    root = RESEARCH / "knowledge_v4_2"
    manifest = json.loads((root / "manifest.json").read_bytes())
    t = result.tables
    t["sources"] = [
        {"file": f, "sha256": sha256(root / f), "expected": manifest["outputs_sha256"][f]} for f in FILES
    ]
    result.check("archived_digests", [r["file"] for r in t["sources"] if r["sha256"] != r["expected"]], [])
    k1, k2, k3a, k3b = [json.loads((root / f).read_bytes()) for f in FILES[:4]]
    with (root / FILES[-1]).open(encoding="utf-8-sig") as stream:
        n = sum(int(r["h2_operational_n"] or 0) for r in csv.DictReader(stream))
    result.check("units", n, 14090)
    result.check("axioms", k1["axioms"]["violations"], dict.fromkeys(("A1", "A2", "A3", "A4"), 0))
    result.check("holdout", k2["calibration"]["heldout_rows"], 1203)
    result.check(
        "calibration_cutoff",
        max(k2["calibration"]["train_years"]) < k2["metadata"]["pssi_holdout_year"]
        and k2["calibration"]["heldout_scope"] == "H2_operational_source_record_id",
        True,
    )
    result.check(
        "archived_run",
        manifest["drift"] == [] and k1["axioms"]["passed"] and k3b["quarantine_leakage_count"] == 0,
        True,
    )
    result.check(
        "archived_csv_hashes",
        [
            d["experiment"]
            for d, f in zip((k3a, k3b), FILES[2:4], strict=True)
            if sha256((root / f).with_suffix(".csv")) != d["csv_sha256"]
        ],
        [],
    )
    t["frontier"] = k2["frontier"]
    result.check(
        "frontier_feasible",
        bool(t["frontier"]) and all(r["spent_yuan"] <= r["budget_yuan"] for r in t["frontier"]),
        True,
    )
    t["calibration"] = [dict(threshold=k, **v) for k, v in k2["calibration"]["thresholds"].items()]
    t["archived_pcst"] = [dict(split=k, **v) for k, v in k3a["splits"].items()]
    t["archived_retrieval"] = [
        dict(corpus=k, arm=a, **v) for k, arms in k3b["metrics"].items() for a, v in arms.items()
    ]
    observed = seed_panel()
    t["projection"] = [
        {"metric": k, "documented": v, "observed": observed[k], "difference": observed[k] - v}
        for k, v in EXPECTED.items()
    ]
    result.check("projection_differences", [r for r in t["projection"] if r["difference"]], [])
    result.kpis = {
        "units": n,
        "axioms": k1["axioms"],
        "holdout": k2["calibration"]["heldout_rows"],
        "calibration": {k: v for k, v in k2["calibration"].items() if k != "thresholds"},
        "holdout_year": k2["metadata"]["pssi_holdout_year"],
        "frontier_points": len(t["frontier"]),
        "seed_panel": observed,
        "manifest_sha256": sha256(root / "manifest.json"),
        "archived_run": {key: manifest[key] for key in ("skip_mps", "cloud_calls", "seed", "drift")},
        "archived_retrieval_questions": k3b["queries"],
        "archived_violations": k3b["quarantine_leakage_count"],
    }
    if not skip_blind_pack and all(g.passed for g in result.gates):
        result.kpis["blind_pack"] = blind_pack(out, providers, normative)
        result.check(
            "blind_permissions", (Path(out) / "blind_pack_v4_3/mapping.json").stat().st_mode & 0o777, 0o600
        )
    return result
