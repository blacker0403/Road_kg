import json

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span
from pavement_knowledge.knowledge_v4_2.normative_corpus import CORPUS
from pavement_knowledge.prediction_v3_3 import appendix_c_benchmark as c


def test_verified_equations_age_knots_and_sun_limit():
    anchors = {f"式(C.2.5-{i})" for i in (1, 2, 3)}
    with CORPUS.open(encoding="utf-8") as stream:
        for line in stream:
            if "5421-2018" in line and "C.2.5" in line:
                r = json.loads(line)
                if r["clause_number"] in anchors:
                    assert r["review_status"] == "approved" and check_span(r["source_locator"], r["raw_text"])
                    anchors.remove(r["clause_number"])
    assert not anchors
    assert c.modified_s_age(10, .01, .1) == pytest.approx(30 + 70/(1+.01*np.e))
    assert c.exponential_age(10, 99, .1) == pytest.approx(99/np.e)
    np.testing.assert_allclose(c.sun_s_curve([0, 10], 10, 2), [100, 100*(1-1/np.e)])
    np.testing.assert_allclose(c.piecewise_age([0, 1, 3, 5, 7, 9], [0, 2, 4, 6, 8],
                                               [100, 98, 94, 90, 30]), [100, 99, 96, 92, 60, 30])


def test_age_fit_and_anchoring_reproduce_then_remove_ceiling_lock():
    ages = np.arange(1., 21.)
    x = c.modified_s_age(ages, .015, .23)
    y = c.modified_s_age(ages+1, .015, .23)
    curves = c.fit_age_curves(ages, x, y, np.ones(len(x)))
    assert curves["modified_s_age"] == pytest.approx(dict(a0=.015, a1=.23))
    h = np.arange(6)
    assert (c.legacy.curve("modified_s", 100, h, {"a1": .23}) == 100).all()
    for name, params in curves.items():
        forecast = c.anchored_curve(name, 100, 8, h, params)
        assert forecast[0] == 100 and np.all(np.diff(forecast) <= 0)
    new = c.anchored_curve("modified_s_age", 100, np.array([[2], [8]]), h, curves["modified_s_age"])
    assert new[1, 1] < new[0, 1] < 100
    with pytest.raises(ValueError):
        c.anchored_curve("modified_s_age", 95, -1, 3, curves["modified_s_age"])


def test_forecast_join_preserves_row_order_and_rejects_future_fits():
    q = pd.DataFrame(dict(route_id="A", segment_id=["2", "1"], as_of_year=2021))
    forecasts = q.assign(horizon=1, target_year=2022, trained_through=2021, y=[84., 98.]).iloc[::-1]
    np.testing.assert_array_equal(c._aligned(forecasts, q, [1], ["y"])["y"], [[84], [98]])
    with pytest.raises(ValueError, match="cutoff"):
        c._aligned(forecasts.assign(trained_through=2022), q, [1], ["y"])
    with pytest.raises(ValueError, match="Missing matched"):
        c._aligned(forecasts.head(1), q, [1], ["y"])


def test_nine_forward_pairs_share_clean_endpoints_and_causal_labels(tmp_path):
    summary = c.save_benchmark(tmp_path)
    assert len(summary) == 9*(8*5+2*5+2+1)
    assert summary.groupby(["as_of_year", "target_year", "indicator"]).n.nunique().eq(1).all()
    assert summary.groupby(["as_of_year", "target_year"]).ngroups == 9
    assert summary.trained_through.eq(summary.as_of_year).all()
    assert summary.regime_tag.eq("exploratory_post_unsealing").equals(summary.target_year.eq(2025))
    assert summary[summary.model.ne("prediction_v3_2")].monotonic_violations.sum() == 0
    assert summary.loc[(summary.indicator == c.PCI) & (summary.target_year == 2025), "n"].eq(11052).all()
    assert summary.query("indicator == 'pqi' and as_of_year == 2021").n.le(7923).all()
    assert summary.query("model == 'prediction_v3_2'").scenario.eq("medium").all()
    assert (summary[["mae", "rmse", "bias"]].notna()).all().all()
    info = json.loads((tmp_path/"appendix_summary.json").read_text())
    assert all(info["cohorts"][str(t)]["latest_label"] <= t for t in c.ORIGINS)
    with pytest.raises(FileExistsError):
        c.save_benchmark(tmp_path)
