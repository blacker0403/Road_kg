"""Build the P7 index, run evidence queries, or regenerate acceptance examples."""

import argparse
import json
from pathlib import Path
from pavement_knowledge.config import find_project_root
from pavement_knowledge.retrieval.fusion import Retrieval


def examples(service, root):
    directory = root / "results/retrieval"
    directory.mkdir(parents=True, exist_ok=True)
    unit = next(
        c
        for c in service.cases.values()
        if c["case_level"] == "unit_subcase"
        and c["case_quality_grade"] == "B"
        and c["historical_action_and_post_observations"]["reported_year"] >= 2024
        and c["retrospective_pre_state_features"]["pre_structure_category"]
        == "subgrade"
    )
    road = "云罗 S51 上行 A车道 K36+400 历年规范PCI"
    treatment = "普通微表处的路况条件和排除条件"
    fixture = {
        "highway_grade": "expressway",
        "pavement_type": "asphalt",
        "pci": {"value": 87, "unit": "index_0_100"},
        "rqi": {"value": 92, "unit": "index_0_100"},
        "rdi": {"value": 95, "unit": "index_0_100"},
        "rut_depth_mm": {"value": 5, "unit": "mm"},
        "untreated_severe_crack_or_pothole": False,
    }
    requests = [
        dict(text=road),
        dict(text=treatment, inputs=fixture),
        dict(case_id=unit["case_id"]),
        dict(text=road, as_of_date="2023-12-31", knowledge_time_mode="strict_as_of"),
        dict(
            text="云罗 S51 上行 A车道 K36+400 2023年普通微表处适用条件和相似案例",
            inputs={"maintenance_stage": "preventive"},
        ),
        dict(
            text="新博 G0422 上行 A车道 K938+000 2023年普通微表处适用条件和相似案例",
            inputs={"maintenance_stage": "preventive"},
        ),
    ]
    results = [service.query(**q) for q in requests]
    rules = []
    for label, changes in [
        ("双版本阈值差异", {}),
        (
            "预防养护条件齐全",
            {
                "maintenance_stage": "preventive",
                "pci": {"value": 90, "unit": "index_0_100"},
            },
        ),
        ("排除条件命中", {"rut_depth_mm": {"value": 31, "unit": "mm"}}),
        ("关键量纲缺失", {"maintenance_stage": "preventive", "pci": 95}),
    ]:
        inputs = fixture | changes
        result = service.query(text=treatment, inputs=inputs)
        rules.append(
            dict(
                scenario=label,
                input_kind="illustrative_conditions_real_rules",
                inputs=inputs,
                rule_trace=result["rule_trace"],
                conflicts=result["conflicts"],
            )
        )
    for filename, items in (
        ("retrieval_examples", results),
        ("rule_inference_examples", rules),
    ):
        (directory / (filename + ".jsonl")).write_text(
            "".join(
                json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in items
            ),
            encoding="utf8",
        )
    print(
        [
            (
                r["query_id"],
                len(r["graph"]["paths"]),
                len(r["retrieved_cases"]),
                len(r["retrieved_clauses"]),
            )
            for r in results
        ]
    )
    print([r["rule_trace"][0]["status"] for r in rules])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--build", action="store_true")
    p.add_argument("--examples", action="store_true")
    p.add_argument("--text")
    p.add_argument("--request", type=Path, help="UTF-8 JSON query arguments")
    args = p.parse_args()
    root = find_project_root()
    service = Retrieval(root, args.build)
    try:
        if args.examples:
            examples(service, root)
        if args.text or args.request:
            req = (
                json.loads(args.request.read_text("utf-8-sig"))
                if args.request
                else {"text": args.text}
            )
            print(
                json.dumps(
                    service.query(**req), ensure_ascii=False, default=str, indent=2
                )
            )
    finally:
        service.close()
