"""Select locally traceable anchors. Only categorical results are visible to the graph."""

import csv
from datetime import date
import json

from pavement_knowledge.agent import annual_trial, economics, portfolio, quantities
from pavement_knowledge.agent.tools import digest
from pavement_knowledge.audits.manifest_guard import sha256

from . import OUT
from .catalog import TOPICS
from .packets import SEED
from .replay import chain, read


def check(condition):
    if not condition:
        raise ValueError("case_source_not_verified")


def trial(snapshot, p, *, replace_window):
    # Independent, invented inputs for one otherwise eligible atom. No H4 example or price is copied.
    year = snapshot["years"][0]
    slot = dict(start=date(year, 5, 3), end=date(year, 5, 6), crew="demo", diversion="detour",
                construction_verified=True, traffic_verified=not replace_window, permits_verified=True)
    slots = [slot]
    if replace_window:
        slots.append(dict(slot, start=date(year, 6, 10), end=date(year, 6, 12), traffic_verified=True))
    pool = dict(pool="example", kind="preventive", budget_yuan=72000,
                factors=dict(cost_yuan=dict(weight=1.0, direction="lower")))
    item = dict(project_id=p["project_id"], method=sorted(p["methods"])[0], pool="example", priority="normal",
                threshold_confirmed=True, prior="new" if replace_window else "carry", cost_yuan=61000,
                quantity_km=0.01, slots=slots, survey={k: "example" for k in snapshot["survey"]},
                finding="unchanged", enhancement=None)
    data = dict(plan_id=snapshot["plan_id"], year=year, source="fiction", basis="illustration",
                previous_review="fiction", pools=[pool], items=[item])
    scenario = annual_trial.AnnualTrial.model_validate_json(json.dumps(data, default=str))
    out = annual_trial.simulate(scenario, snapshot)
    line = out["lines"][p["project_id"]]
    check(out["all_suggested"] and not out["released"] and len(line["attempts"]) == len(slots)
          and line["selected_slot"]["start"] == str(slots[-1]["start"]))
    return dict(input=scenario.model_dump(mode="json"), output=out)


def economic_control():
    cost = dict(evidence="demo", review_status="synthetic", comparable=True, price_basis="scenario",
                discount=0.035, years=3, initial=72000, rebuild=[0]*4, maintenance=[0, 2900, 3300, 3600],
                last_life=6, detour_differs=True, users=[2800, 400, 300, 200])
    curves = dict(kind="paired_response", evidence="demo", review_status="synthetic",
                  weights={k: 0.25 for k in economics.INDICES},
                  baseline={k: [85, 81, 78, 76] for k in economics.INDICES},
                  treated={k: [93, 92, 88, 85] for k in economics.INDICES})
    result = economics.evaluate(cost, curves)
    check(result["bcr_per_yuan_year"] is not None and not result["gaps"])
    return dict(cost=cost, curves=curves, output=result)


def charge_control(included):
    base = dict(scope="fiction", contract="trial", basis="test", start=date(2027, 1, 1),
                end=date(2027, 7, 1), start_m=10, end_m=450, unit="job", rate_unit="job", quantity=1)
    main = portfolio.Charge(**base, line_id="a", category="routine", rate_yuan=700,
                            work=("clean", "seal") if included else ("clean",))
    work = portfolio.Charge(**base, line_id="b", category="engineering", rate_yuan=65,
                            work=("seal",), included_in="a" if included else None)
    result = portfolio.ledger([main, work])
    check(not result["gaps"] and bool(result["included"]) == included)
    net = portfolio.available("total", 900, inspection=60, routine=700, reserved=80, committed_net=0)
    check(0 < net < work.rate_yuan)
    return dict(items=[item.model_dump(mode="json") for item in (main, work)], output=result, net=str(net))


def collect():
    (d1, d2, d3, d4), _ = chain()
    snapshot = read(d4 / "snapshot.json")
    integration = read(OUT / "integration.json")
    check(all(s["matched"] for s in integration) and
          [s["source_manifest"] for s in integration] == [sha256(d / "manifest.json") for d in (d1, d2, d3, d4)])
    cases, provenance, controls = [], {}, {}
    seen = set()

    def select(source, key, route, predicate):
        candidates = [x for x in source if x["route_id"] == route and predicate(x)
                      and x.get("segment_id", x.get("segments", [None])[0]) not in seen]
        pick = min(candidates, key=lambda x: digest([SEED, x[key]]))
        seen.add(pick.get("segment_id", pick.get("segments", [None])[0]))
        return pick, len(candidates)

    def pair(topic, left, right, *, anchor=None, n=None, sources=None):
        group = list(TOPICS).index(topic) + 1
        # Route IDs, project/segment keys and source digests never leave this local provenance file.
        if anchor:
            provenance[topic] = dict(eligible=n, files=sources, record_hash=digest(anchor),
                identity={k: anchor[k] for k in ("route_id", "segment_id", "project_id", "source_record_id")
                          if k in anchor})
        for variant, facts in enumerate((left, right)):
            kind = ("real", "controlled")[variant] if anchor else "synthetic"
            cases.append(dict(id=f"Q{2*group-1+variant:02d}", group=topic, stage=f"H{(group-1)//3+1}",
                              kind=kind, facts={k: facts.get(k, "absent") for k in TOPICS[topic].sources}))

    def rows(d, name):
        with (d / (name + ".jsonl")).open() as f:
            yield from map(json.loads, f)

    units = {u["segment_id"]: u for u in snapshot["units"]}
    u, n = select(rows(d1, "units"), "segment_id", "S6_HEHUIGUAN",
                  lambda r: r["status"] == "pci_fallback" and bool(r["missing_components"]))
    p, = [r for r in rows(d2, "predictions") if r["segment_id"] == u["segment_id"]]
    check(p["source_record_id"] == u["source_record_id"] and p["basis"] == "pci_trend_only"
          and p["target_year"] == u["evaluation_year"] + 1 and set(p["bands"]) == {"pci_standard"})
    pair("mode", dict(mode="single", link="linked"), dict(mode="five", link="mismatch"),
         anchor=u, n=n, sources=["H1/units.jsonl", "H2/predictions.jsonl"])
    u, n = select(rows(d1, "units"), "segment_id", "G80_GUANGYUN", lambda r: r["status"] == "quality_blocked")
    z = units[u["segment_id"]]
    check(z["follow_up"] == "隔离复测" and "scores" not in z and z["project_id"] is None)
    pair("quality", dict(quality="held", quarantine="shield"), dict(quality="active", projection="counted"),
         anchor=u, n=n, sources=["H1/units.jsonl", "H4/snapshot.json#units"])
    pair("asof", dict(archive="early", identity="same"), dict(archive="late", alternative="nobackup"))

    s, n = select(rows(d2, "assessments"), "segment_id", "G2518_YUNLUO",
                  lambda r: "safety_recheck" in r.get("need", {}).get("actions", []))
    check("safety_recheck" in units[s["segment_id"]]["actions"] and not snapshot["feedback"])
    pair("safety", dict(alert="risk", field="open"), dict(alert="ordinary", damage="damage"),
         anchor=s, n=n, sources=["H2/assessments.jsonl", "H4/snapshot.json#feedback"])
    t, n = select(rows(d2, "assessments"), "segment_id", "S14_XINYANG_EAST",
                  lambda r: "decline_review" in r.get("need", {}).get("actions", [])
                  and "safety_recheck" not in r["need"]["actions"])
    trend = t["need"]["decline"]
    check(trend["above_reference"] and len(trend["sources"]) == 3 and all(trend["sources"])
          and trend["comparability"] == "unverified")
    pair("trend", dict(series="drop", comparable="unsure"), dict(series="drop", comparable="comparable"),
         anchor=t, n=n, sources=["H2/assessments.jsonl#need.decline"])
    pair("rut", dict(layer="deep", strength="weak"), dict(layer="surface", treatment="planned"))

    def eligible(p):
        return not p["area_gaps"] and not {"safety_recheck", "rehab_review"}.intersection(p["actions"])

    a, n = select(rows(d3, "projects"), "project_id", "S14_XINYANG_WEST",
                  lambda p: eligible(p) and sum(bool(o["main_trial"]) for o in p["options"]) >= 2)
    check(not quantities.scope_gaps(a["measurement"]) and all(o["approved_cost_yuan"] is None for o in a["options"]))
    check("structure_boundary" in quantities.scope_gaps(dict(a["measurement"], structures=[])))
    pair("area", dict(scope="plain", quote="range"), dict(scope="boundary", split="unsplit"),
         anchor=a, n=n, sources=["H3/projects.jsonl#measurement,options"])
    b, n = select(rows(d3, "projects"), "project_id", "S51_YUNLUO", eligible)
    limits = read(d3 / "manifest.json")["limitations"]["economics"]
    check(set(limits["gaps"]) == {"paired_response_required", "comparable_life_cycle_cost_required"}
          and b["forecast"]["knowledge_kind"] == "model_prediction")
    controls["benefit"] = economic_control()
    pair("benefit", dict(curves="baseline", cost="nocost"), dict(curves="paired", cost="comparable_cost"),
         anchor=b, n=n, sources=["H3/projects.jsonl#forecast", "H3/manifest.json#limitations.economics"])
    controls["charge"] = [charge_control(v) for v in (True, False)]
    pair("charge", dict(contract="included", inclusion="covered"), dict(contract="additional", extra="exceeded"))

    for topic, route in (("prior", "S6_HEHUIGUAN"), ("window", "S51_YUNLUO")):
        project, n = select(snapshot["projects"], "project_id", route, lambda p: not p["upstream_checks"])
        controls[topic] = trial(snapshot, project, replace_window=topic == "window")
        if topic == "prior":
            r, = [r for r in snapshot["routes"] if r["route_id"] == route]
            check(all(v is None for v in r["previous"].values()) and not snapshot["feedback"])
            pair(topic, dict(previous="unconfirmed", files="missing"), dict(previous="carry", trial="feasible"),
                 anchor=project, n=n, sources=["H4/snapshot.json#routes.previous,feedback,projects"])
        else:
            resources = [r for r in snapshot["resources"] if r["route_id"] == route]
            check(len(resources) == 4 and all(r["available"] is None for r in resources)
                  and project["window"] is None)
            pair(topic, dict(funds="nofunds", slot="noslot"), dict(funds="funded", slot="alternate"),
                 anchor=project, n=n, sources=["H4/snapshot.json#resources,projects"])
    pair("change", dict(change="cause", cause="invalid"), dict(change="price", pool="rescale"))
    with (d1 / "members.csv").open(encoding="utf-8-sig") as f:
        links = list(csv.DictReader(f))
    requests = {t["task_id"]: t for t in read(d1 / "tasks.json")}
    check(requests.keys() == {r["task_id"] for r in links})
    grouping = dict(members=len(links), fixed=len({r["fixed_group_id"] for r in links}),
                    bundles=len(requests), subjects=len({r["subject_id"] for r in links}))
    return dict(cases=cases, provenance=provenance, controls=controls, grouping=grouping)
