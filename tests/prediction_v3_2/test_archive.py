"""Regression witnesses only. No reference levels enter the state equations."""
from pathlib import Path

import pandas as pd


def test_guangyun_archived_problem():
    base = Path("archive/pre_remediation_20261215/data/prediction_v3_1")
    unit = [("segment_id", "=", "G80_GUANGYUN_DOWN_B_83200_83300")]
    annual = pd.read_parquet(base/"operational_2025_v3_1.parquet", filters=unit)
    assert annual.as_of_year.tolist() == [2025]
    assert annual.pci_standard_t.tolist() == [88.96]
    assert annual.pci_standard_median_forecast.round(2).tolist() == [86.48]
    old = pd.read_parquet(base/"5yr_ipcw_envelope_v2_1.parquet",
                          filters=unit+[("scenario", "=", "medium")]).sort_values("horizon")
    assert old.target_year.tolist() == list(range(2026, 2031))
    assert old.pci_stabilized_ipcw.round(2).tolist() == [92.03, 92.98, 93.17, 93.07, 92.80]
    assert old.model.eq("markov_5yr_v2_1").all()
    assert not {"treatment", "method_id", "treatment_year", "recovery"} & set(old)
    assert "novachip" not in old.to_string().lower()
