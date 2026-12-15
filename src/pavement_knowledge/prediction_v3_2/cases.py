"""Two traceable case extracts and prospective construction timing comparisons."""
import numpy as np
import pandas as pd

from . import CFG, META, ROOT
from .intervention_model import Treatment
from .simulator import simulate

GUANGYUN = "G80_GUANGYUN_DOWN_B_83200_83300"
YUNLUO = "G2518_YUNLUO_DOWN_D_316300_316400"
ANNUAL = ROOT/"data/prediction_v3_1/operational_2025_v3_1.parquet"
FIVE = ROOT/"data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet"


def case_tables(pairs, base, posterior, forecast, fitted):
    decay, obs, model = fitted
    selection = [("segment_id", "=", GUANGYUN)]
    annual = pd.read_parquet(ANNUAL, filters=selection)
    old = pd.read_parquet(FIVE, filters=selection+[("scenario", "=", "medium")])
    natural = forecast[forecast.segment_id.eq(GUANGYUN) & forecast.scenario.eq("medium")]
    compare = natural.merge(old[["target_year", "pci_stabilized_ipcw"]], on="target_year", validate="1:1")
    compare = compare.merge(annual[["target_year", "pci_standard_median_forecast"]], on="target_year", how="left")
    hist_cols = ["segment_id", "as_of_year", "after_eval_year", "pci_standard_t", "target_pci_standard_t1",
                 "sri_t", "target_sri_t1", "pci_locator_t", "pci_locator_t1", "raw_history_t", "raw_history_t1",
                 "trans_crack_m_t", "trans_crack_m_state_t1", "trans_patch_m_t", "trans_patch_m_t1",
                 "long_patch_m_t", "long_patch_m_t1", "block_patch_m2_t", "block_patch_m2_t1", "evidence_class",
                 "event_ids", "candidate_count", "neighbor_n", "neighbor_rises", "suspected_routine_patch"]
    history = pairs.loc[pairs.segment_id.isin([GUANGYUN, YUNLUO]), hist_cols]
    unit = base.segment_id.eq(GUANGYUN)
    results, receipts, audits = [], [], []
    for method in ["TRT_NOVACHIP", CFG["policy_method"]]:
        for timing in ["pre_inspection", "post_inspection"]:
            plan = Treatment(treatment_id=method, segment_id=GUANGYUN, treatment_year=CFG["origin"]+2,
                             timing=timing)
            ref, alt, info, audit, _ = simulate(base[unit], posterior[unit], decay, obs,
                                              requests=[plan], treatment_model=model)
            np.testing.assert_array_equal(ref.x_mean, compare.x_mean)
            np.testing.assert_array_equal(ref.y_mean, compare.y_mean)
            if info[0]["applied_rho"] is None:
                pd.testing.assert_frame_equal(ref, alt)
            results.append(alt.assign(treatment_id=method, timing=timing, treatment_year=plan.treatment_year,
                                      effective_year=plan.effective_year, evidence_tier=info[0]["evidence_tier"],
                                      scenario_source=info[0]["scenario_source"], x_difference=alt.x_mean-ref.x_mean,
                                      y_difference=alt.y_mean-ref.y_mean, uncertainty_source="state+loss+inspection"))
            receipts.extend(info)
            audits.append(dict(method=method, timing=timing, **audit))
    return (dict(guangyun_comparison=compare, case_evidence=history, construction_timing=pd.concat(results),
                 crn_checks=pd.DataFrame(audits)), receipts)
