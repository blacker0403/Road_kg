"""Verify a route's repeat treatments in an isolated workbench, including a saved-version restart."""
from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
import csv
import json
import os
import time

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app
from scripts.planning_v1.folds import read_project

API = "/api/v6"


def offline(folder):
    if not (folder/"projects").is_dir() or folder.is_relative_to(Path.cwd()):
        raise ValueError("Use a freshly imported temporary workspace.")
    return TestClient(create_agent_v6_app(folder/"renewal-test",projects_root=folder/"projects",default_mode="offline"))


def ok(response):
    if response.status_code != 200:
        raise ValueError(f"Workbench HTTP {response.status_code} on {response.request.url.path.rsplit('/',1)[-1]}")
    return response.json()


def auth(c):
    v=ok(c.get(API+"/health"))
    c.headers.update({"Origin":"http://testserver","X-V6-Host-Token":v["host_token"]})
    return v["ui_defaults"]


def trial(folder, output, route):
    manager,pid,host=read_project(folder)
    if host.meta.display_name!="七线达标口径隔离核查":
        raise ValueError("Use the purpose-created offline test project.")
    start = time.monotonic()
    root=f"{API}/projects/{pid}/libraries"
    with offline(folder) as c:
        options=auth(c)
        s=ok(c.post(API+"/sessions",json=dict(project_id=pid,mode="offline",stack_profile="research_v4",**options)))
        sid=s["session_id"]
        message=f"对{route}编制五年规划，PQI大于90为优等路，优等路率高于88%，反求最低养护资金。"
        turn=ok(c.post(API+"/sessions/"+sid+"/chat",json=dict(message=message)))["turn"]
        plan,=[r for r in turn["receipts"] if r.get("artifact_kind")=="plan" and r.get("ok")]
        m=plan["metrics"]
        audit=m["template_metadata"]["assessment"]
        assert {t["route_id"] for t in audit["years"][0]["routes"]}=={route}
        print("plan",m["funding_status"],m["spend_yuan"],"renewals",audit["renewal_actions"],flush=True)
        expected=dict(expected_data_version=m["data_version"],expected_parameter_version=m["parameter_version"])
        saved=ok(c.post(root+"/save_from_artifact",json=dict(session_id=sid,artifact_id=plan["artifact_id"],**expected)))
        path=root+"/"+saved["library_id"]
        assert saved["summary"]["template_metadata"]["assessment"]["digest"]==audit["digest"]
        print("saved",flush=True)
    with offline(folder) as c:
        auth(c)
        check=ok(c.get(path+"/section_audit"))
        assert check["cost_matches"] and check["counts_match"]
        assert check["scheduled"]==m["scheduled_units"]+audit["renewal_actions"]
        assert check["renewal_actions"]==audit["renewal_actions"]
        assert check["gap_sections"]==0 and check["inconsistent_sections"]==0
        assert check["cross_year_units"]==0
        for y in m["yearly_panel"]:
            page = ok(c.get(path,params=dict(year=y["year"],limit=1)))
            assert page["count"]==y["treated_units"]
            assert all(x["scheduled_year"]==y["year"] for x in page["rows"])
        print("read back",check["scheduled"],check["physical_scheduled"],flush=True)
        payload = c.get(path+"/export.csv")
        assert payload.status_code==200
        rows=list(csv.DictReader(StringIO(payload.content.decode("utf-8-sig"))))
        assert len(rows)==m["total_segments"]
        xlsx=c.get(path+"/export.xlsx")
        assert xlsx.status_code==200
        workbook=load_workbook(BytesIO(xlsx.content),read_only=True)
        matrix=workbook.worksheets[0].values
        headers=next(matrix)
        checks=[(f"{y}年投入资金（元）",f"{y}年分项回升与后续衰减",f"{y}年计价依据",
                 f"{y}年养护情景PQI差值") for y in m["years"]]
        fields={k:headers.index(k) for items in checks for k in items}
        receipts = [0]*len(checks)
        renewals = 0
        for csv_row, excel_row in zip(rows,matrix,strict=True):
            actions = 0
            for t,(price,gain,basis,delta) in enumerate(checks):
                bill=round(float(csv_row[price])*100)
                assert bill==round(float(excel_row[fields[price]])*100)
                receipts[t]+=bill
                if bill:
                    actions+=1
                    assert csv_row[gain] and csv_row[basis] and excel_row[fields[gain]]==csv_row[gain]
                if csv_row[delta]:
                    assert abs(float(csv_row[delta])-excel_row[fields[delta]])<1e-7
            renewals+=max(actions-1,0)
        workbook.close()
        assert renewals==audit["renewal_actions"]
        assert receipts==[round(y["spend_yuan"]*100) for y in m["yearly_panel"]]
        print("exports reconciled",flush=True)
        result=dict(route=route,summary={k:m[k] for k in ("total_segments","spend_yuan","scheduled_units",
                        "scheduled_sections","funding_status","minimum_required_yuan","funding_gap_yuan")},
                    tool_sequence=[r["tool_name"] for r in turn["receipts"]],reopened=True, equal_bills=True,
                    checked_rows=len(rows),spend_yuan=[r/100 for r in receipts], renewal_actions=renewals,
                    section_audit={k:check[k] for k in ("cash","scheduled","physical_scheduled","cost_matches",
                        "counts_match","sections","gap_sections","cross_year_units","inconsistent_sections")},
                    csv_sha256=sha256(payload.content).hexdigest(),xlsx_sha256=sha256(xlsx.content).hexdigest(),
                    elapsed_s=round(time.monotonic()-start,3))
        with output.open("x") as stream:
            json.dump(result,stream,ensure_ascii=False,allow_nan=False,indent=2)


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--route",default="G80")
    args=parser.parse_args()
    trial(args.folder.resolve(),args.output,args.route)

