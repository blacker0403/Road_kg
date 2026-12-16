"""Reproduce a local study on a temporary copy. Print aggregate metrics only."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

import numpy as np

from pavement_knowledge.agent_v5.library_store import Libraries, Preview, export
from pavement_knowledge.agent_v5.portfolio_v2.decay import NAMES
from pavement_knowledge.agent_v5.portfolio_v2.preview import compare
from pavement_knowledge.agent_v5.regional_forecast import hindcast, regional_projection
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager


def verify(manager, project, model):
    meta = manager.get_project(project)
    libs = Libraries(manager)
    trial = libs.preview(project, Preview(expected_version=meta.parameter_version, decay_model=model))
    saved = libs.save(project, trial["summary"]["id"])["summary"]
    key = saved["id"]
    reopened = Libraries(manager)
    header, rows = reopened.read(project,key)
    assert header == saved and header["demand_count"] == len(rows)
    if rows.empty:
        return dict(model=model, demands=0)
    assert rows.segment_id.is_unique and Counter(rows.status) == header["counts"]
    funded = rows[rows.status.eq("拟安排")]
    assert set(funded.segment_id).isdisjoint(rows.loc[rows.comparable_count.lt(2),"segment_id"])
    for row in funded.itertuples():
        assert {o["year"] for o in row.options} == {row.year}
        assert len({o["family"] for o in row.options}) == row.comparable_count
        picked = next(o for o in row.options if o["id"] == row.method_id)
        assert row.price_source == picked["unit_price_source"] and row.life_source and row.recovery_source
        assert row.estimate_yuan == picked["estimate_yuan"]
        np.testing.assert_allclose(picked["pci_path"],row.pci_plan_path)
        np.testing.assert_allclose(picked["score_path"],row.plan_path)
    for _,section in funded.groupby("section"):
        ordered = section.sort_values("start_m")
        for column in ("year","route_id","direction_key","lane_code","highway_grade","method_id","estimate_level"):
            assert section[column].nunique(dropna=False)==1
        spec = header["method_evidence"][ordered.method_id.iloc[0]]["scenario"]
        assert ordered.end_m.iloc[-1]-ordered.start_m.iloc[0] >= spec["min_length_m"]-1e-6
        assert np.allclose(ordered.end_m.to_numpy()[:-1],ordered.start_m.to_numpy()[1:],atol=1e-6,rtol=0)
        assert round(ordered.setup_yuan.sum()*100)==round(spec["setup_yuan"]*100)
    total = 0
    for year in header["years"]:
        annual = funded.loc[funded.year.eq(year["year"])]
        cents = sum(round(v*100) for v in annual.allocated_yuan)
        assert cents == round(year["spend_yuan"]*100)
        assert year["cap_yuan"] is None or cents <= round(year["cap_yuan"]*100)
        assert year["funded_units"] == len(annual)
        assert year["sections"] == annual.section.nunique()
        total += cents
    assert total == round(header["spend_yuan"]*100)
    assert header["total_yuan"] is None or total <= round(header["total_yuan"]*100)
    data = csv.DictReader(StringIO(export(header,rows).decode("utf-8-sig")))
    csv_count = csv_total = 0
    for line in data:
        csv_count += 1
        csv_total += round(float(line["拟安排金额（元）"] or 0)*100)
        if line["状态"] == "拟安排":
            assert line["工法单价出处"] and line["采用年限出处"] and line["恢复比例出处"]
    assert csv_total == total and csv_count == len(rows)
    page = reopened.page(project,key,status="拟安排")
    assert len(funded) == page["count"]
    for row in page["rows"][:3]:
        view = compare(manager,meta,row["segment_id"],year=row["year"],decay_model=model)
        method = next(o for o in view["methods"] if o["id"] == row["method_id"])
        assert method["state"] == "可比选" and method["estimate_yuan"] == row["estimate_yuan"]
        np.testing.assert_allclose(method["pci_path"],row["pci_plan_path"])
        np.testing.assert_allclose(method["score_path"],row["plan_path"])
    return dict(model=model, counts=header["counts"], comparison=header["comparison"], categories=header["categories"],
                sections=header["scheduled_sections"], spend_yuan=header["spend_yuan"], csv_records=csv_count,
                annual_yuan=[y["spend_yuan"] for y in header["years"]], algorithm=header.get("algorithm"),
                remaining_rate_gaps=sum(bool(y["gap_pp"]) for y in header["assessments"]),
                remaining_mean_gaps=sum(bool(y["mean_gap"]) for y in header["assessments"]),
                goals=len(header["assessments"]), overlap_units=header["support"]["overlap_units"],
                undirected=header["support"]["direction_review_units"],
                strategies={s["strategy"]:s.get("spend_yuan") for s in header["alternatives"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--model",choices=NAMES,default="markov")
    parser.add_argument("--check-models",action="store_true")
    args = parser.parse_args()
    source = WorkspaceManager().project_dir(args.project)
    files = [source/f for f in ("metadata.json","parameters.json","units.parquet","panel.parquet","interpolations.parquet")
             if (source/f).is_file() and not (source/f).is_symlink()]
    def fingerprints():
        return [sha256(p.read_bytes()).hexdigest() for p in files]
    before = fingerprints()
    with TemporaryDirectory(prefix="roadkg-v5-") as folder:
        root = Path(folder)/"projects"
        target = root/args.project
        target.mkdir(parents=True)
        for p in files:
            shutil.copyfile(p,target/p.name)
        manager = WorkspaceManager(root)
        result = verify(manager,args.project,args.model)
        if args.check_models:
            meta = manager.get_project(args.project)
            year = max(meta.years)
            back = hindcast(manager,meta,year,args.model,compare_models=True)
            result["common_sample"] = back.get("comparison",[])
            result["hindcast"] = {}
            for model in NAMES:
                forecast = regional_projection(manager,meta,year,decay_model=model)
                back = hindcast(manager,meta,year,model)
                result["hindcast"][model] = dict(through=year,
                    projected=forecast["history_support"].get("projected_units",0),
                    **(back["rows"][0] if back["rows"] else dict(reason=back["reason"])))
    assert before == fingerprints()
    print(json.dumps(result | dict(inputs_unchanged=True),ensure_ascii=False,indent=2,allow_nan=False))


if __name__ == "__main__":
    main()
