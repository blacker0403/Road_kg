"""Validate the frozen inputs before joining engineering units to priced alternatives."""
import json

import numpy as np
import pandas as pd

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from . import H3_DIR, KV4_DIR, P2_DATA, P3_DATA, ROOT

H3_MANIFEST = H3_DIR / "manifest.json"
P3_MANIFEST = ROOT / "results/research/prediction_v3/manifest.json"
EVIDENCE = KV4_DIR / "evidential_unit_matrix.csv"
REFERENCE = ROOT / "configs/agent/h3_reference.yaml"
STANDARD = ROOT / "data/standard/JTG_T 5310-2026 公路养护决策技术规范.md"
PINS = {
    H3_MANIFEST: "9e22e489c6cb901dfedf382093c26ed226a86a1d5091eb320e0fc07fbc63f646",
    P3_MANIFEST: "7cadd0caafb18ff6608387586623e28c81e38a2eb5ec658c4221220ae5795d2c",
    P2_DATA: "a8a9e6d85319da4a052c79aba2dd9092ea127233e27ee1f3220b294acb56e2cc",
    EVIDENCE: "be6cc8bd690a589408d065fda9bb4908bded9d6b7c7824e26963e991d8c5d419",
    REFERENCE: "3e2a8dd75f63109960afa2df428152466996729e21eeb4a5818781661f30f436",
    ROOT / "src/pavement_knowledge/agent/ranking.py": "8d26c99d281bf4f96236a4a558b4acb9c16db574b1e43a37a973ea6cbb769e13",
    STANDARD: "69f36d86bed828dd86543b9e0c6d0c6c501038b282699c5519642503c425fd67",
}
QUANTILES = (5, 8, 10, 20, 25, 50, 75, 88, 90, 95)
UNIT = "segment_id"
METHOD = "treatment_id"


def verify_inputs():
    seals = verify_all_protected_manifests(ROOT)
    assert seals["all_intact"], seals
    for path, expected in PINS.items():
        assert sha256(path) == expected, path
    h3 = json.loads(H3_MANIFEST.read_text())["files"]
    members = {H3_DIR / f: h3[f] for f in ("projects.csv", "options.csv", "adjacent.csv", "prices.json")}
    members[P3_DATA] = json.loads(P3_MANIFEST.read_text())[str(P3_DATA.relative_to(ROOT))]
    for path, expected in members.items():
        assert sha256(path) == expected, path
    return dict(protected=seals, inputs_sha256={str(k.relative_to(ROOT)): v for k, v in (PINS | members).items()})


def _clusters(units):
    adjacent = pd.read_csv(H3_DIR / "adjacent.csv")
    index = units.reset_index().set_index("project_id")["index"]
    units["cluster_id"] = units["priced_cluster_id"] = ""
    units["cluster_has_bridge"] = units["cluster_has_unpriced"] = False
    for i, row in adjacent.iterrows():
        ids = index.loc[row.草案ID.split("、")].tolist()
        part = units.loc[ids]
        assert part.cluster_id.eq("").all()
        assert all(part[col].eq(row[key]).all() for col, key in
                   [("route_id", "路段"), ("direction", "方向"), ("lane", "车道")])
        assert np.array_equal(part.start_m.to_numpy()[1:], part.end_m.to_numpy()[:-1])
        assert (part.start_m.iloc[0], part.end_m.iloc[-1]) == (row.起点米, row.终点米)
        cluster = f"H3-{i+1:02}"
        units.loc[ids, "cluster_id"] = cluster
        units.loc[ids, "cluster_has_bridge"] = part.structure.eq("桥梁").any()
        blocked = part.dedicated_verification_queue
        units.loc[ids, "cluster_has_unpriced"] = blocked.any()
        # Never bundle across an unpriced gap, even inside a review cluster.
        for j, run in part[~blocked].groupby(blocked.cumsum()):
            units.loc[run.index, "priced_cluster_id"] = f"{cluster}-{j+1}"
    assert len(adjacent) == 29 and units.cluster_id.ne("").sum() == 79


def load_dataset():
    audit = verify_inputs()
    names = {"草案ID": "project_id", "单元ID": UNIT, "路段": "route_id", "方向": "direction",
             "车道": "lane", "起点米": "start_m", "终点米": "end_m", "原构造物": "structure",
             "普通路段试算限制": "verification_reason", "检测面积㎡": "area_m2", "原PQI": "observed_pqi",
             "评分来源": "source_record_id", "可试算数": "priced_count"}
    h = pd.read_csv(H3_DIR / "projects.csv")
    u = h[list(names)].rename(columns=names)
    u["safety_recheck"] = h.H2复核事项.str.contains("safety_recheck")
    u["dedicated_verification_queue"] = u.priced_count.eq(0)
    assert len(u) == u[UNIT].nunique() == u.project_id.nunique() == 388
    assert u.safety_recheck.sum() == 95 and u.dedicated_verification_queue.sum() == 78
    _clusters(u)

    keys = [UNIT, "route_id", "source_record_id", "as_of_year", "target_year"]
    traffic = "natural_traffic_veh_per_day"
    p2 = pd.read_parquet(P2_DATA, columns=keys + ["pqi_t", "service_age_years", traffic, "traffic_year",
                                                  "traffic_source_record_id", "traffic_source_granularity"])
    grids = [f"{k}_q{q:02}" for k in ("pqi", "pci_standard") for q in QUANTILES]
    forecasts = ["pci_standard_prob_lt90_cdf", "pci_standard_conformal_lo", "pci_standard_conformal_hi",
                 "pqi_mean_forecast", "pqi_median_forecast", *grids]
    p3 = pd.read_parquet(P3_DATA, columns=keys + forecasts)
    u = u.merge(p2, on=keys[:3], how="left", validate="1:1").merge(p3, on=keys, how="left", validate="1:1")
    assert u.as_of_year.eq(2025).all() and u.target_year.eq(2026).all()
    assert np.isfinite(u[forecasts + ["pqi_t", "service_age_years"]]).all().all()
    assert u.pci_standard_prob_lt90_cdf.between(0, 1).all()
    assert (u.observed_pqi - u.pqi_t).abs().max() <= 0.0050001
    missing = u[traffic].isna()
    assert u.loc[missing, "route_id"].value_counts().to_dict() == {"G80_GUANGYUN": 4, "S51_YUNLUO": 1}
    assert u.loc[~missing, "traffic_source_granularity"].eq("toll_section_direction").all()
    assert u.loc[~missing, "traffic_year"].le(2025).all()
    same = u.traffic_year.eq(2025).fillna(False)
    assert same.sum() == 164 and np.array_equal(u.loc[same, traffic], h.loc[same, "同年收费断面方向自然车每天"])
    u["traffic_interval_uncertain"] = missing
    route = p2[p2.traffic_year.le(2025)].groupby("route_id")[traffic]
    for side, bound in [("lo", route.min()), ("hi", route.max())]:
        u["traffic_" + side] = u[traffic].fillna(u.route_id.map(bound))
    assert (u.traffic_hi[missing] > u.traffic_lo[missing]).all()

    e = pd.read_csv(EVIDENCE, usecols=[UNIT, METHOD, "candidate", "Bel", "Pl", "U", "region"])
    e = e[e.candidate]
    assert set(e[UNIT]) == set(u[UNIT])
    u["max_pos_l1_bel"] = u[UNIT].map(e[e.region.eq("POS_L1")].groupby(UNIT).Bel.max())
    assert u.max_pos_l1_bel.between(0, 1).all()
    cols = {"单元ID": UNIT, "工法ID": METHOD, "互斥备选ID": "option_id", "价格来源ID": "price_id",
            "主体试算下限元": "cost_lo", "主体试算上限元": "cost_hi"}
    o = pd.read_csv(H3_DIR / "options.csv", usecols=list(cols)).rename(columns=cols)
    assert o.cost_lo.isna().equals(o.cost_hi.isna())
    o = o.dropna(subset=["cost_lo"]).merge(e.drop(columns="candidate"), on=[UNIT, METHOD], validate="1:1")
    o = o.merge(u, on=UNIT, validate="m:1")
    assert len(o) == o.option_id.nunique() == 724 and o[UNIT].nunique() == 310
    assert o.structure.eq("路基").all() and o.region.eq("POS_L1").all()
    assert (u[UNIT].map(o[UNIT].value_counts()).fillna(0) == u.priced_count).all()
    prices = json.loads((H3_DIR / "prices.json").read_text())
    for method, group in o.groupby(METHOD):
        price = prices["prices"][method]
        assert price["is_reference_only"] and group.price_id.eq(price["cost_ref_id"]).all()
        assert len(group) == prices["by_method"][method]["trials"]
        np.testing.assert_allclose(group.cost_lo, group.area_m2 * price["price_min"])
        np.testing.assert_allclose(group.cost_hi, group.area_m2 * price["price_max"])
    o["cost_mid"] = (o.cost_lo + o.cost_hi) / 2
    return u, o, audit
