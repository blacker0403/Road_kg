"""Annual category sums must survive a change of class after the previous service expires."""
from copy import deepcopy
import csv
from io import BytesIO, StringIO
import json

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
from pavement_knowledge.decision_v4_1.template_exporter import (
    build_template_library, export_template_csv, export_template_xlsx,
)
from tests.planning_v1.test_renewal import problem, unit, M


def test_renewal_class_and_annual_sumif_use_the_action_in_the_specific_year():
    cfg, req, _ = problem(h=4)
    rehab = "TRT_REHAB_SINGLE_MILL_PATCH"
    cfg["treatments"][rehab] = dict(deepcopy(cfg["treatments"][M]), name="单层挖补",
                                     category="rehabilitation", price_hi=4.)
    cells = [unit(0), unit(1)]
    for u in cells:
        u.eligible_methods = [M, rehab]
    lock = planner.LockedYears(3, frozenset((u.segment_id, t, k) for u in cells for t,k in [(0, M), (2, rehab)]))
    plan = planner.run_unified_rolling_plan(cells, req, cfg, locked=lock)
    assert [r["preventive_wan_yuan"] for r in plan.yearly_panel] == [.153, 0, 0, 0]
    assert [r["rehab_wan_yuan"] for r in plan.yearly_panel] == [0, 0, .303, 0]
    template = build_template_library(result=plan)
    exported = list(csv.DictReader(StringIO(export_template_csv(template).decode("utf-8-sig"))))
    wb = load_workbook(BytesIO(export_template_xlsx(template)))
    detail, annual = wb.worksheets[:2]
    fields = {v.value: v.column for v in detail[1]}
    for offset, expected in enumerate(("预防性养护", "", "结构性修复", "")):
        header = f"{2026+offset}年计划处治类别"
        assert header in fields
        assert all(row[header] == expected for row in exported)
        col = get_column_letter(fields[header])
        assert [(detail[f"{col}{i}"].value or "") for i in (2, 3)] == [expected]*2
        for name, tag in [("F","预防性养护"),("G","结构性修复"),("I","预防性养护"),("J","结构性修复")]:
            formula = annual[f"{name}{offset+2}"].value
            assert f'!${col}$2:${col}$3,"{tag}"' in formula
    wb.close()


def test_annual_formula_fix_preserves_the_planning_release():
    from pavement_knowledge.core import manifests
    from tests.planning_v1.test_release import ROOT, INVENTORY

    path = "configs/agent_v6/releases/workbench_annual_classes_20261229_sha256.json"
    pin = "0c43e318618c37a1b808406f05d11645ccf4b11097ac614142911c8b560af08e"
    assert manifests.sha256(ROOT / INVENTORY) == pin
    parent = json.loads((ROOT / INVENTORY).read_text())
    child = json.loads((ROOT / path).read_text())
    assert child["previous_lock"] == INVENTORY and child["previous_lock_sha256"] == pin
    assert child["directories"] == parent["directories"] and child["artifacts"] == parent["artifacts"]
    assert parent["active"].keys() <= child["active"].keys() and child["active"][INVENTORY] == pin
    changed = {k for k,v in child["active"].items() if parent["active"].get(k) != v}
    assert changed == {INVENTORY, "src/pavement_knowledge/decision_v4_1/template_exporter.py",
                       "tests/planning_v1/test_annual_classes.py"}
    assert child["annual_class_paths"] == sorted(changed - {INVENTORY})
    latest = manifests.mainline_lock(ROOT)
    if manifests.LOCK == path:
        assert latest == child
    else:
        assert latest["active"][path] == manifests.sha256(ROOT / path)
    assert manifests.verify_mainline(ROOT)["drift"] == []
