"""Check the release-specific path conventions before any analytical reads."""
import json
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import duckdb

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import client_checksums, published_path, release_path, relocated
from pavement_knowledge.prediction_v3_1.integrity import hashes, protect

from . import CONFIG, ROOT


def check_file(path, expected):
    if not path.is_file() or sha256(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")
    return expected


def verify_inputs(cfg, catalog):
    local = cfg["local"]
    seals = protect()
    inputs, docs = {}, {}
    for key, pin in local["pins"].items():
        path = ROOT / local[key] / "manifest.json"
        inputs[str(path.relative_to(ROOT))] = check_file(path, pin)
        docs[key] = json.loads(path.read_text())
    for key, files in {"h1": ["units.jsonl"], "h2": ["assessments.jsonl"],
                       "h3": ["projects.csv", "options.csv", "adjacent.csv", "prices.json"]}.items():
        for name in files:
            path = Path(local[key]) / name
            inputs[str(path)] = check_file(ROOT / path, docs[key]["files"][name])
    for key, doc in docs.items():
        for section in ("code_sha256", "tests_sha256", "inputs_sha256", "outputs_sha256"):
            for name, expected in doc.get(section, {}).items():
                path = Path(local[key])/name if section == "outputs_sha256" and key != "phase_b" else Path(name)
                actual = published_path(ROOT, path) if key in ("phase_a", "phase_b") else release_path(ROOT, path)
                inputs[str(actual.relative_to(ROOT))] = check_file(actual, expected)
    phase_b = docs["phase_b"]["protected"]
    for name, expected in phase_b["inputs_sha256"].items():
        actual = published_path(ROOT, name)
        inputs[str(actual.relative_to(ROOT))] = check_file(actual, expected)
    if phase_b["frontend"] != seals["frontend"]:
        raise ValueError("Frontend seal changed")
    for name in ("evidential_unit_matrix_v4_1.parquet", "voi_workorder_preview.csv"):
        check_file(ROOT/local["phase_a"]/name, docs["phase_a"]["outputs_sha256"][name])
    for name in (local["predictions"], local["envelope"]):
        check_file(ROOT/name, docs["phase_b"]["outputs_sha256"][name])
    check_file(ROOT/catalog["source"], docs["h3"]["price_source"]["sha256"])
    verify_prices(catalog, ROOT/local["h3"]/"prices.json", ROOT/local["database"])
    # Capture even files outside upstream manifests, e.g. the shared H3 economics implementation.
    for directory in ("src/pavement_knowledge/agent", "src/pavement_knowledge/decision_v2",
                      "src/pavement_knowledge/knowledge_v4_1", "src/pavement_knowledge/prediction_v3_1",
                      local["phase_a"], local["phase_b"], local["legacy"]):
        inputs.update(hashes(p for p in relocated(ROOT, directory).rglob("*") if p.is_file()
                             and "__pycache__" not in p.parts and p.name != ".DS_Store"))
    inputs.update(hashes([ROOT/"uv.lock", ROOT/"pyproject.toml"]))
    return dict(core=seals["core"], frontend=seals["frontend"], additional=seals["additional"],
                client_checksums=client_checksums(ROOT), inputs_sha256=inputs, drift=[])


def verify_prices(catalog, h3_path, database=ROOT/"databases/pavement_knowledge.duckdb"):
    prices = json.loads(h3_path.read_text())["prices"]
    with duckdb.connect(str(database), read_only=True) as db:
        approved = {row[0]: row[1:] for row in db.execute("""
            SELECT cost_ref_id, treatment_id, raw_price_text, price_min, price_max
            FROM cost_references WHERE review_status='approved' AND is_reference_only
                AND normalized_unit_status='verified_yuan_per_m2' AND file_sha256=?
        """, [sha256(ROOT/catalog["source"])]).fetchall()}
    with ZipFile(ROOT/catalog["source"]) as doc:
        tables = ElementTree.fromstring(doc.read("word/document.xml")).findall(".//{*}tbl")
    for method, spec in catalog["treatments"].items():
        if "source_cell" not in spec:
            continue
        table, column, label, price, life = spec["source_cell"]
        rows = tables[table].findall("{*}tr")
        cells = ["".join(t.text or "" for t in rows[r].findall("{*}tc")[column].iterfind(".//{*}t"))
                 for r in (0, 5, 4)]
        if cells[0] != label or price not in cells[1] or cells[2] != life:
            raise ValueError(f"Reference price/life cell mismatch: {method}")
        years = [int(x) for x in life.removesuffix("以上").removesuffix("年").split("~")]
        if (spec["life_years"] != [min(years), max(years)]
                or spec.get("life_open_upper_bound", False) != life.endswith("年以上")):
            raise ValueError(f"Reference life mismatch: {method}")
        amount = price.split("元/m2")[0].rsplit("的", 1)[-1]
        values = [float(v) for v in amount.replace("-", "~").split("~")]
        bounds = min(values), max(values)
        ref_row = (spec.get("proxy_treatment", method), price, *bounds)
        if (approved.get(spec["source_ref"]) != ref_row
                or (spec["price_lo"], spec["price_hi"]) != bounds):
            raise ValueError(f"Approved price mismatch: {method}")
        if method in prices:
            ref = prices[method]
            if (ref["cost_ref_id"], ref["price_min"], ref["price_max"], ref["is_reference_only"]) != (
                    spec["source_ref"], spec["price_lo"], spec["price_hi"], True):
                raise ValueError(f"H3 price mismatch: {method}")


def code_hashes():
    return hashes([*CONFIG.glob("*.yaml"), ROOT/"src/pavement_knowledge/core/economics.py", *Path(__file__).parent.glob("*.py"),
                   *(ROOT/"scripts/decision_v3").glob("*.py"), *(ROOT/"tests/decision_v3").glob("*.py")])
