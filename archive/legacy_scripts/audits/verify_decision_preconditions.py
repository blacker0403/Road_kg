"""Verify the decision boundary against the archived post-unsealing sample, without fitting."""
from collections import Counter
import json

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction.normative import SUBINDICES
from pavement_knowledge.prediction_v2 import ROOT, POST
from pavement_knowledge.prediction_v2.decision_service import DecisionService, DecisionQuery
from pavement_knowledge.prediction_v2.models_v2 import MAIN


def verify():
    service = DecisionService()
    registry = service.registry
    panel, forecasts, operational = (service.artifact(k) for k in ("panel", "historical_predictions", "operational"))
    dropped = sorted(service.excluded)
    hits = Counter()
    with service.connect() as db:
        valid = db.execute("""SELECT count(*), count(DISTINCT b.segment_id),
            countif(b.input_mode='pci_fallback'), countif(b.input_mode='pci_fallback'
                AND (b.pqi_forecast IS NOT NULL OR b.prob_pqi_lt90 IS NOT NULL)),
            countif(b.segment_id IN (SELECT unnest(?)))
            FROM read_parquet(?) b JOIN segment_master s USING(segment_id,route_id,direction_code,lane_code,
            start_stake_m,end_stake_m) JOIN inspections i ON i.inspection_id=b.inspection_id
            AND i.source_record_id=b.source_record_id AND i.evaluation_year=b.as_of_year
            AND abs(i.pci_standard-b.pci_standard_t)<0.00001""", [dropped, str(operational)]).fetchone()
        assert valid[0] == valid[1] == db.execute("SELECT count(*) FROM read_parquet(?)",
                                                 [str(operational)]).fetchone()[0]
        assert valid[3:] == (0, 0)
        lanes = dict(db.execute("SELECT source_record_id,lane_code FROM read_parquet(?)",
                                [str(operational)]).fetchall())
        cursor = db.execute("SELECT * FROM read_parquet(?)", [str(operational)])
        names = [c[0] for c in cursor.description]
        query = DecisionQuery(treatment_id="TRT_MICRO_SURFACING", maintenance_stage="general_maintenance")
        while batch := cursor.fetchmany(250):
            for values in batch:
                row = dict(zip(names, values))
                item = service._item(row, query, registry, lanes, {})
                if row["input_mode"] == "full_5":
                    checks = {c["field"]: c for r in item["rules"] for c in r["checks"]}
                    for field, key in (("pci", "pci_standard"), ("rqi", "rqi")):
                        assert checks[field]["interval_basis"] == "joint_5"
                        assert checks[field]["bounds"] == (row[key+"_joint_lo"], row[key+"_joint_hi"])
                    hits["full_5_joint_checked"] += 1
                    continue
                assert item["decision_limits"]["pci_trend_only"] and not item["rules"]
                assert item["normative_status"] == "insufficient_data" and item["field_inspection_checklist"]
                assert set(item["model_predictions"]) == {"pci_standard", "pqi_risk_status"}
                hits["fallback_guarded"] += 1
        assert hits["fallback_guarded"] == valid[2]
        assert hits["full_5_joint_checked"] + hits["fallback_guarded"] == valid[0]

        def covered(kind):
            return " AND ".join(f"b.target_{i}_t1 BETWEEN f.{i}_{kind}_lo AND f.{i}_{kind}_hi"
                                for i in SUBINDICES)

        count, marginal, joint = db.execute(f"""SELECT count(*),countif({covered('conformal')}),
            countif({covered('joint')}) FROM read_parquet(?) b JOIN read_parquet(?) f USING(panel_row_id)
            WHERE b.as_of_year=2024 AND b.input_mode='full_5' AND b.eval_target_full_5 AND f.model=?""",
            [str(panel), str(forecasts), MAIN]).fetchone()
        assert count and joint > marginal
    protected = verify_all_protected_manifests(ROOT)
    assert protected["all_intact"]
    return dict(regime_tag=POST, operational_units=valid[0], **hits, quarantined_segments=len(dropped),
                full_5_complete_targets=count, marginal_simultaneous_hits=marginal, joint_hits=joint,
                protected_manifests=len(protected["manifests"]),
                inputs_sha256={str(p.relative_to(ROOT)): sha256(p) for p in
                    [panel, forecasts, operational, service.data/"panel_manifest_v2.json",
                     ROOT/"results/research/knowledge_v3/active_rules_v3.json"]})


if __name__ == "__main__":
    report = json.dumps(verify(), indent=2, ensure_ascii=False)
    path = ROOT / "results/research/decision_preconditions/verification.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report + "\n")
    print(report)
