"""Check the legacy HTTP contract and replay three source-bound engineering examples."""

import json
import os
from pathlib import Path
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from pavement_knowledge.api.main import create_app
from pavement_knowledge.api.service import OPERATIONS
from pavement_knowledge.config import find_project_root, load_config


S51 = "S51_YUNLUO_UP_A_36400_36500"
XINBO = "G0422_XINBO_DOWN_B_885800_885900"
CASE = "CASE_SUB_MEVT_00011_G0422_XINBO_UP_A_938000_938100"
QUESTION = "新博 G0422 下行 B 车道 K885+800 的档案有车辙记录吗？如果现场有车辙，能否采用普通微表处？"


def post(client, operation, payload):
    response = client.post(f"/api/v1/{operation}", json=payload)
    return {"operation": operation, "request": payload, "http": response.status_code,
            "response": response.json()}


def raw_source(client, source_id):
    return post(client, "get_source_evidence", {"source_id": source_id})


def replay(client):
    fact = post(client, "get_inspection_history", {"segment_id": S51, "year": 2023})
    pqi = next(row for row in fact["response"]["data"]["items"] if row["source_table_type"] == "PQI")
    cell = post(client, "get_source_evidence", {"locator": pqi["source_locator"].rsplit("!", 1)[0] + "!V830"})
    raw = raw_source(client, pqi["source_record_id"])
    assert pqi["rdi"] == raw["response"]["data"]["raw_values"]["RDI"] == cell["response"]["data"]["cell"]["value"] == 97.33

    payload = {"segment_id": XINBO, "text": QUESTION, "treatment_id": "TRT_MICRO_SURFACING", "limit": 5}
    complex_reply = post(client, "get_knowledge_context", payload)
    context = complex_reply["response"]["data"]
    pci_rows = [row for row in context["inspection_history"] if row["source_table_type"] == "asphalt_PCI"]
    raw_pci = [raw_source(client, row["source_record_id"]) for row in pci_rows]
    assert pci_rows and all(row["distress_observation_status"] == "inspected_no_distress" for row in pci_rows)
    assert all(item["http"] == 200 and item["response"]["status"] == "ok" for item in raw_pci)
    assert not context["distress"] and not context["candidate_treatments"]
    verdict = next(row for row in context["rule_trace"] if row["treatment_id"] == "TRT_MICRO_SURFACING")
    assert verdict["status"] == "insufficient_information" and verdict["missing_fields"]
    rule_sources = [raw_source(client, rule["clause_id"]) for rule in verdict["rules"]]
    assert rule_sources and all(item["http"] == 200 and item["response"]["data"]["kind"] == "clause" for item in rule_sources)

    strict = {"knowledge_time_mode": "strict_as_of", "as_of_date": "2023-12-31"}
    strict_reply = post(client, "get_knowledge_context", payload | strict)
    strict_data = strict_reply["response"]["data"]
    items = strict_data["road_context"]
    assert not any(items.get(key) for key in ("segments", "structures", "traffic", "references"))
    assert not any(strict_data[key] for key in ("inspection_history", "distress", "maintenance_history", "retrieved_cases"))
    assert not strict_data["graph"]["paths"] and not strict_data["candidate_treatments"]
    assert any("可用日期" in item for item in strict_data["missing_information"])
    time_source = raw_source(client, pqi["source_record_id"])
    time_source = post(client, "get_source_evidence", time_source["request"] | strict)
    assert time_source["response"]["status"] == "no_data"
    future = post(client, "retrieve_standard", {"text": "养护阈值", "standard": "JTG/T 5310-2026"} | strict)
    assert future["response"]["status"] == "no_data"

    return [
        {"id": "P17_EX01", "type": "simple_observed_fact", "result": fact, "row": pqi,
         "raw_row": raw, "raw_cell": cell},
        {"id": "P17_EX02", "type": "retrospective_compound_missing_condition", "result": complex_reply,
         "raw_asphalt_pci_rows": raw_pci, "rule_sources": rule_sources},
        {"id": "P17_EX03", "type": "strict_history_engineering_abstention", "result": strict_reply,
         "source_gate": time_source, "future_edition_gate": future},
    ]


def compatibility(client, examples):
    road = {"segment_id": S51}
    operations = {name: road for name in OPERATIONS[:6]} | {
        "get_treatment_info": {"treatment_id": "TRT_MICRO_SURFACING"},
        "get_cost_reference": {"treatment_id": "TRT_HET_Y_A"},
        "retrieve_standard": {"text": "普通微表处的路况条件", "limit": 3},
        "retrieve_similar_cases": {"case_id": CASE, "limit": 3},
        "retrieve_knowledge_graph": road | {"hops": 2, "limit": 3},
        "check_applicability": {"treatment_id": "TRT_MICRO_SURFACING"},
    }
    openapi = client.get("/openapi.json").json()["paths"]
    responses = [post(client, name, payload) for name, payload in operations.items()]
    responses += [examples[1]["result"], examples[0]["raw_cell"]]
    assert len(OPERATIONS) == 14 and {item["operation"] for item in responses} == set(OPERATIONS)
    records = []
    for item in responses:
        name = item["operation"]
        reply = item["response"]
        data = reply["data"] or {}
        records.append({"operation": name, "request": item["request"], "http": item["http"],
                        "status": reply["status"], "source_count": len(reply["source_ids"]),
                        "item_count": len(data["items"]) if "items" in data else None,
                        "post_declared": "post" in openapi.get(f"/api/v1/{name}", {})})

    urls = ["/", "/api/v1/catalog", "/api/v1/experiments", "/api/v1/rrf_calibration"]
    index = client.get("/").text
    urls.extend(f"/app/{name}" for name in ("styles.css", "dashboard.js", "knowledge_graph.js", "experiment_results.js")
                if f"/app/{name}" in index)
    experiments = client.get("/api/v1/experiments").json()["data"]
    urls.extend(sorted({url for figure in experiments["figures"] for url in figure["formats"].values()}))
    assets = {url: client.get(url).status_code for url in urls}
    return {"operations": records, "demo_http_assets": assets,
            "frozen_demo_experiment_version": experiments["version"],
            "legacy_contract_pass": all(r["post_declared"] and r["http"] == 200 and r["status"] in ("ok", "no_data")
                                        for r in records),
            "demo_http_pass": all(code == 200 for code in assets.values())}


def run(root: Path):
    out = root / "results/research/research_delivery"
    out.mkdir(parents=True, exist_ok=True)
    index = root / load_config(root=root).paths.retrieval_index_dir
    previous = os.environ.get("PK_RETRIEVAL_INDEX_DIR")
    try:
        with TemporaryDirectory(prefix="route-a-p17-") as temp:
            isolated = Path(temp) / "index"
            copytree(index, isolated, ignore=ignore_patterns(".lock"))
            os.environ["PK_RETRIEVAL_INDEX_DIR"] = str(isolated)
            with TestClient(create_app(root)) as client:
                examples = replay(client)
                summary = compatibility(client, examples)
    finally:
        if previous is None:
            os.environ.pop("PK_RETRIEVAL_INDEX_DIR", None)
        else:
            os.environ["PK_RETRIEVAL_INDEX_DIR"] = previous

    for filename, value in (("query_replays.json", examples), ("api_compatibility.json", summary)):
        (out / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert summary["legacy_contract_pass"] and summary["demo_http_pass"], out / "api_compatibility.json"
    print(f"Verified {len(examples)} source-bound examples, {len(summary['operations'])} legacy APIs, "
          f"and {len(summary['demo_http_assets'])} Demo HTTP resources")


if __name__ == "__main__":
    run(find_project_root())
