"""Match measured quantities to their original location, symptoms and investigation evidence."""
from functools import lru_cache

import numpy as np
import pandas as pd

from ..workspace_manager import records
from .knowledge import DISTRESSES, condition_sets, distress_index

# A column can represent different damage types on asphalt and cement. Never
# sum a width, percentage, patch trace or rut depth as a damaged area.
CEMENT = {"cracking_or_broken_slab_m2":"破碎板", "pothole_area_m2":"坑洞",
          "raveling_or_exposure_m2":"露骨", "longitudinal_crack_m":"纵向裂缝", "transverse_crack_m":"横向裂缝"}
ASSOCIATED = ["route_id","segment_id","direction_code","lane_code","start_m","end_m","source_locator",
              "pavement_type","highway_grade","pci_standard_t","pqi_t","rqi_t","rdi_t","rut_depth_mm","pssi",
              "traffic_year","natural_traffic_veh_per_day","heavy_vehicle_veh_per_day","structure_category",
              "base_intact","structural_strength_adequate","ambient_temperature_c","surface_dry","traffic_class",
              "traffic_load_class"]
FIELDS = {*ASSOCIATED,*DISTRESSES}


@lru_cache(maxsize=1)
def by_name():
    return {(d["pavement_type"],d["name"]):d for d in distress_index().values()}


def quantities(frame):
    for pavement, fields in (("asphalt",DISTRESSES),("cement",CEMENT)):
        if "pavement_type" not in frame:
            return
        group = frame[frame.pavement_type.eq(pavement)]
        if group.empty:
            continue
        for field, name in fields.items():
            if field not in group:
                continue
            values = pd.to_numeric(group[field], errors="coerce")
            valid = values.where(values.ge(0) & np.isfinite(values))
            yield pavement, name, field, valid


def node_for(pavement, name):
    key = "水泥板裂缝" if pavement == "cement" and name.endswith("裂缝") else name
    return by_name().get((pavement, key))


def observations(frame):
    out = [[] for _ in range(len(frame))]
    for surface, name, field, values in quantities(frame):
        node = node_for(surface,name)
        for i in values.index[values.gt(0)]:
            out[i].append(dict(name=name, field=field, quantity=float(values.at[i]),
                               unit="㎡" if field.endswith("_m2") else "m",
                               distress_id=node["id"] if node else None))
    return out


@lru_cache(maxsize=512)
def investigation_ids(surface, grade, category, symptoms, base_intact=None, strength=None):
    """Direct readers to the relevant Annex B rows, with their conditions still attached."""
    preventive = category == "预防养护"
    rehab = category in ("修复养护复核","养护调查")
    if not (preventive or rehab):
        return ()
    rows = [x for x in condition_sets() if x["pavement_type"] == surface and
            (not preventive or x["stage"] == "预防养护") and (not rehab or x["stage"] != "预防养护")]
    if surface == "cement" and rehab:
        hits = [x for x in rows if any(s in x["distress"] for s in symptoms)]
        if hits:
            rows = hits
    if surface == "asphalt" and rehab:
        # The table describes a conjunction. A compatible row is still conditional on
        # damage depth/extent and remaining layers. Do not infer those facts from PCI.
        if base_intact is not None:
            rows = [x for x in rows if ("基层结构破坏" != x["distress"]) == base_intact]
        if strength is not None:
            rows = [x for x in rows if ("结构强度充足" in x["condition"]) == strength]
    if grade in ("class_1","expressway"):
        rows = [x for x in rows if x["condition"] != "适用于二级及二级以下等级公路"]
    return tuple(x["id"] for x in rows)


def investigation(row, category):
    return list(investigation_ids(row["pavement_type"],row["highway_grade"],category,
                                  tuple(row["distresses"]),row["base_intact"],row["structural_strength_adequate"]))


def statistics(frame, *, key=None, offset=0, limit=5):
    """Unit counts and quantities are separate; repeated symptoms are not independent road lengths."""
    items = []
    for pavement, name, field, values in quantities(frame):
        code = pavement + "." + field
        if key is not None and key != code:
            continue
        positive = values[values.gt(0)].sort_values(ascending=False, kind="stable")
        top = positive.iloc[offset:offset+limit]
        example = frame.loc[top.index].reindex(columns=ASSOCIATED).assign(quantity=top)
        node = node_for(pavement, name)
        items.append(dict(key=code, name=name, pavement_type=pavement, field=field,
                          distress_id=node["id"] if node else None,
                          unit="㎡" if field.endswith("_m2") else "m", units=len(positive),
                          measured=int(values.count()), missing=int(values.isna().sum()),
                          quantity=float(values.sum()) if values.count() else None,
                          locations=records(example), offset=offset,
                          methods=[link["treatment_id"] for link in node["methods"]] if node else [],
                          hypotheses=[c["layer"] for c in node["causes"]] if node else []))
    return items
