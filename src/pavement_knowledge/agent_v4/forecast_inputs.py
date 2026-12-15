"""Build origin features without requiring an observation at t+1."""
import duckdb
import pandas as pd

from pavement_knowledge.core import panel_builder as panel
from pavement_knowledge.core.forecast_primitives import SETTINGS
from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_1.panel_adapter import feature_columns

from . import mounted_database
from .data_onboarding import SCORES
from .model_bundle import CUTOFF

HISTORY_KEYS = ["segment_id", "as_of_year"]
OBSERVATIONS = [*HISTORY_KEYS, "source_record_id", *SCORES]


def structural_availability(query, bundle):
    # Mirror Features.transform: a thickness conflict masks all thickness inputs before inference.
    columns = [c for c in bundle.model.features.names if c.endswith("_thickness_cm")]
    unknown = query.structure_effective_time_unknown.fillna(True)
    usable = query[columns].notna().any(axis=1) & ~query.has_thickness_conflict.eq(True).fillna(False)
    return unknown, unknown & usable


def with_history(rows, past=None):
    """Use the training panel's exact-year lags and expanding population statistics."""
    observed = rows.reindex(columns=OBSERVATIONS)
    if past is not None:
        earlier = past[past.segment_id.isin(rows.segment_id)]
        observed = pd.concat([earlier.reindex(columns=OBSERVATIONS), observed], ignore_index=True)
    history = panel.add_history(observed.rename(columns={"as_of_year": "evaluation_year"}))
    history = history.rename(columns={"evaluation_year": "as_of_year"})
    maxima = history.groupby("segment_id", sort=False)[SCORES].expanding().max().droplevel(0)
    for name in SUBINDICES:
        history[name+"_rolling_max_le_t"] = maxima[name+"_t"]
    history["history_length_years"] = history.history_years_count_le_t
    history["cold_start_no_prev_pci"] = history.pci_standard_t_minus_1.isna()
    derived = history.drop(columns=["source_record_id", *SCORES])
    base = rows.drop(columns=derived.columns.difference(HISTORY_KEYS), errors="ignore")
    return base.merge(derived, on=HISTORY_KEYS, validate="1:1")


def mounted_annual(*, context):
    """Select annual winners through the frozen origin, including unpaired baselines."""
    with duckdb.connect(str(mounted_database()), read_only=True) as db:
        matches = db.execute(panel.INSPECTION_MATCHES_SQL, [min(SETTINGS["base_years"]), CUTOFF]).df()
        annual, winners = panel.select_annual_inspections(matches, SETTINGS["min_coverage"])
        annual = annual.assign(as_of_year=annual.evaluation_year)
        if not context:
            return annual[OBSERVATIONS]
        current = annual[annual.as_of_year.eq(CUTOFF)]
        db.register("prediction_bases", current)
        db.register("prediction_inspection_winners", winners)
        # Same as-of gates and surface-maintenance proxy as the frozen K1 feature set.
        facts = db.execute(panel.CONTEXT_SQL).df()
    rows = current.drop(columns="pci_repaired_t").merge(facts, on=panel.KEY, validate="1:1")
    rows["structure_effective_time_unknown"] = rows.structure_effective_time_status.fillna("unknown").eq("unknown")
    rows["traffic_outlier_mask"] = rows.traffic_is_suspected_outlier.eq(True).fillna(False)
    for col, cap in SETTINGS["traffic_caps"].items():
        rows[col] = rows[col].clip(0, cap).mask(rows.traffic_outlier_mask)
    return rows[feature_columns(rows)], annual[annual.as_of_year.lt(CUTOFF)][OBSERVATIONS]
