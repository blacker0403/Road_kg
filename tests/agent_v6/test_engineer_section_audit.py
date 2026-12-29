"""The saved-version check must cover all scheduled rows across years, without another plan."""
from copy import deepcopy
import csv
import io

from pavement_knowledge.agent_v6 import section_audit as audit
from tests.agent_v6.test_phase1_workbench import PROJECTS, local, ok
from tests.agent_v6.test_engineer_revision import _save_base


def sample(section, start, end, year=2026, **extras):
    return dict(route_id="G1", route_name="示例路段", direction="上行", lane="A", scheduled_year=year,
                start_m=start, end_m=end, length_m=end-start, construction_section_id=section,
                scheduled_method_id="thin", scheduled_method_name="薄层", area_m2=(end-start)*3.75,
                mobilizations=1, setup_yuan=20, total_spend_yuan=100, l2_verified=False) | extras


def test_section_and_across_year_overlap_checks_use_real_coordinates_and_full_costs():
    rows = [sample("A",0,117),sample("A",117,217,mobilizations=0,setup_yuan=0),
            sample("B",80,100,2028),sample("C",100,110,2029),sample("D",0,117,2029,lane="B"),
            sample("E",100,120,year=None),sample("F",217,250,2030),sample("F",270,320,2030,mobilizations=0,setup_yuan=0)]
    initial=deepcopy(rows)
    r = audit.check(rows)
    assert rows==initial
    assert (r["rows"], r["scheduled"], r["positioned"], r["sections"]) == (8,7,7,5)
    assert r["overlap_units"]==3 and r["cross_year_units"]==3 and r["gap_sections"]==1
    assert r["nonstandard_units"]==6 and r["pending_units"]==7
    assert r["shortest"]["section"]=="C" and r["shortest"]["length_m"]==10
    a=next(x for x in r["items"] if x["section"]=="A")
    assert (a["units"],a["length_m"],a["area_m2"],a["cash"],a["setup"])==(2,217,813.75,200,20)
    assert a["start"]=="K0+000" and a["end"]=="K0+217"
    assert r["cash"]==700 and r["setup"]==100
    assert audit.page(r,"B",0,1)["matches"]>=1
    assert len(audit.page(r,"",0,1)["items"])==1 and r["sections"]==5


def test_missing_geometry_or_section_is_unresolved_and_csv_cannot_start_with_formula():
    r=audit.check([sample("=A",0,117,route_name="=evil()"),sample(None,20,30,lane=None),
                   sample("C",500,550,structural_strength_adequate=None,area_m2=None),
                   sample("C",550,600,scheduled_method_id="other",area_m2=None)])
    assert r["unassigned_units"]==1 and r["positioned"]==3
    assert r["inconsistent_sections"]==1 and r["area_m2"] is None
    assert r["shortest"]["section"]=="=A"
    data=list(csv.DictReader(io.StringIO(audit.export(r).decode("utf-8-sig"))))
    assert len(data)==2 and not any(v.startswith("=") for row in data for v in row.values())
    assert audit.check([])["shortest"] is None


def test_read_only_audit_endpoint_retains_project_binding_and_all_section_totals(local):
    root, library, _ = _save_base(local)
    url=root+"/"+library
    before=ok(local.get(root))
    original=local.get(url+"/export.csv").content
    r=ok(local.get(url+"/section_audit?limit=1"))
    assert r["matches"]==r["sections"]==before["libraries"][0]["scheduled_sections"]
    assert r["cash"]==before["libraries"][0]["spend_yuan"]
    assert r["scheduled"]==r["positioned"]==5 and r["counts_match"] and r["cost_matches"]
    assert len(r["items"])==1
    code=r["items"][0]["section"]
    detail=ok(local.get(url+"/section_audit",params={"query":code}))
    assert detail["matches"]==1 and detail["sections"]==r["sections"]
    assert len(local.get(url+"/section_audit.csv").content.decode("utf-8-sig").splitlines()) == r["sections"]+1
    assert local.get(f"{PROJECTS}/road_kg_default/libraries/{library}/section_audit").status_code==404
    assert local.get(url+"/section_audit?limit=401").status_code==422
    assert before==ok(local.get(root)) and local.get(url+"/export.csv").content==original



def test_interval_sweep_matches_direct_pairwise_reference():
    from random import Random
    rng = Random(20261228)
    for _ in range(75):
        samples = []
        for i in range(30):
            start = rng.randrange(20)*100
            samples.append(sample(str(i),start,start+rng.choice([100,150,200,250,800]),
                                  2026+rng.randrange(5),lane=rng.choice(["A","B"])))
        affected, cross = set(), set()
        for i,a in enumerate(samples):
            for j,b in enumerate(samples[:i]):
                if (a["lane"] == b["lane"] and a["start_m"] < b["end_m"] and a["end_m"] > b["start_m"]):
                    affected.update([i,j])
                    if a["scheduled_year"] != b["scheduled_year"]:
                        cross.update([i,j])
        result=audit.check(samples)
        assert (result["overlap_units"],result["cross_year_units"])==(len(affected),len(cross))
