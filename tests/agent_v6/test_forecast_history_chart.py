"""Local-only forecast history and the 8788 workbench's observed/predicted chart."""

from statistics import fmean

import pytest

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.context_manager import bounded_receipt
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter, _series
from pavement_knowledge.agent_v6.schemas import ToolReceipt
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import (
    InferenceError, STATUS_RECEIPT_BYTES, _check_egress, receipt_fields, sanitize_receipt_for_egress, tool_content,
)
from pavement_knowledge.agent_v6.verifiers import _unsafe_message
from tests.agent_v6.test_aci_tools import make_s03
from tests.agent_v6.test_server_v6 import run_panel


@pytest.fixture
def adapter(tmp_path):
    source = tmp_path / "input"
    return DomainAdapter("s03", source, make_s03(source, future=0))


def test_legacy_forecast_keeps_observations_separate_from_model_selection(adapter):
    result = adapter.execute("run_performance_forecast", {"horizon_years": 1}, {"year": 2024})
    row = next(r for r in result.rows if r["start_m"] == 0)
    assert row["historical"] == [{"year": 2023, "pci": 96}, {"year": 2024, "pci": 94}]
    assert row["baseline_pci"] == 94 and row["yearly"] == [{"year": 2025, "pci": 92}]
    assert result.knowledge_kind == row["knowledge_kind"] == "model_prediction"
    assert result.metrics["model"] == "same_site_mean_annual_loss"
    assert result.metrics["valid_values"] == result.metrics["forecastable_segments"] == 12
    current = adapter.execute("run_performance_forecast", {"horizon_years": 1}, {})
    assert all(r["historical"][-1] == {"year": 2025, "pci": 0} for r in current.rows)


def test_local_history_reuses_survey_eligibility_and_the_entire_series_identity(adapter):
    def observation(year, value, name="main", **extra):
        return dict(segment_id="shared", route="G1", section="North", lane="1", direction="UP",
                    start_m=0, end_m=100, score_version="A", fact_id=name, row_key=name,
                    year=year, value=value) | extra

    observations = [
        observation(2025, 87), observation(2017, 0, state="observed_zero"), observation(2024, 89),
        observation(2026, 77), observation(2023, 88, available_year=2026),
        observation(2022, 99, quality_blocked=True), observation(2021, None),
        observation(2020, 80), observation(2020, 81), observation(2019, 85, available_year=2025),
        observation(2025, 61, "lane", lane="2"), observation(2025, 73, "direction", direction="DOWN"),
        observation(2025, 54, "version", score_version="B"), observation(2025, None, "empty", lane="3"),
    ]
    result = adapter._forecast(list(_series(observations, 2025)), {}, 2025, observed_rows=observations)
    assert {r["fact_id"]: r["historical"] for r in result.rows} == {
        "main": [{"year": 2017, "pci": 0}, {"year": 2019, "pci": 85},
                 {"year": 2024, "pci": 89}, {"year": 2025, "pci": 87}],
        "lane": [{"year": 2025, "pci": 61}], "direction": [{"year": 2025, "pci": 73}],
        "version": [{"year": 2025, "pci": 54}], "empty": [],
    }


def test_selected_forecast_can_reuse_indicator_history_without_an_explicit_display_input(tmp_path):
    source = tmp_path / "surveys.csv"
    source.write_text("路线编码,单元编号,评定年份,PCI,RQI\nG1,A,2023,67,96\nG1,A,2024,66,94\nG1,A,2025,65,92\n")
    meta = confirm_and_ingest("region", source, propose_schema_mapping(source), projects_root=tmp_path)
    adapter = DomainAdapter("workspace", tmp_path, meta.project_id, forecast_version="v3_3")
    rows, _ = adapter._analysis_rows({}, 2025, forecast_metric="RQI")
    result = adapter._forecast(list(_series(rows, 2025)), {"horizon_years": 1}, 2025, metric="RQI", history=rows)
    row, = result.rows
    assert row["historical"] == [{"year": 2023, "rqi": 96}, {"year": 2024, "rqi": 94}, {"year": 2025, "rqi": 92}]
    assert row["baseline_rqi"] == 92 and "rqi" in row["yearly"][0]
    assert result.metrics["metric"] == "RQI"
    assert adapter.execute("run_performance_forecast", {"horizon_years": 1}, {"metric": "RQI"}).rows == result.rows


def test_history_stays_in_local_pages_and_never_changes_receipt_pagination_or_wire_bytes(adapter, tmp_path):
    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(adapter, store, "chart")
    args = {"horizon_years": 5}
    original = adapter.execute("run_performance_forecast", args, {})
    first = registry.call("run_performance_forecast", args)
    assert first.ok, first.error
    local = store.read("chart", first.artifact_id)
    assert local == original.rows and all(len(r["historical"]) == 3 for r in local)
    index = 2
    inspected = registry.call("inspect_artifact", {"artifact_id": first.artifact_id, "offset": index})
    assert inspected.ok, inspected.error
    indexed = [dict(row, artifact_row_index=i) for i, row in enumerate(local)]
    for receipt, rows, offset in ((first, original.rows, 0), (inspected, indexed, index)):
        # Use the same content-addressed ID for the legacy view so only the payload is compared.
        legacy_rows = [{k: v for k, v in r.items() if k != "historical"} for r in rows[offset:]]
        expected = bounded_receipt(ToolReceipt(
            ok=True, tool_name=receipt.tool_name, artifact_id=first.artifact_id, artifact_kind="forecast",
            summary="forecast · 12 行 · complete", status="complete", metrics=original.metrics, preview=legacy_rows,
        ), total=12, offset=offset)
        assert receipt.preview and receipt.pagination.truncated
        assert receipt.model_dump_json() == expected.model_dump_json()
        assert "historical" not in receipt_fields(receipt)[1]
        wire = tool_content(sanitize_receipt_for_egress(receipt))
        assert "historical" not in wire and wire == tool_content(sanitize_receipt_for_egress(expected))
    assert store.read("chart", first.artifact_id) == local


@pytest.mark.parametrize("options", [{"filters": {"historical": None}}, {"sort_by": "HiStOrIcAl"}])
def test_inspect_forbids_private_history_filters_and_sort(adapter, tmp_path, options):
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "chart")
    created = registry.call("run_performance_forecast", {})
    assert created.ok
    result = registry.call("inspect_artifact", {"artifact_id": created.artifact_id, **options})
    assert not result.ok and result.error.code == "private_field_forbidden"


def test_v34_project_summary_is_before_paging_and_keeps_only_approved_numeric_fields(tmp_path):
    from tests.prediction_v3_4.test_v3_4_v6_integration import FLAGS, TOOL, adapter, regional

    manager = regional(tmp_path, years=3)
    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(adapter(manager), store, "cohort", flags=FLAGS)
    try:
        for h in (1, 5):
            generated = registry.call(TOOL, {"horizon_years": h})
            assert generated.ok, generated.error
            local = store.meta("cohort", generated.artifact_id).key_metrics
            rows = store.read("cohort", generated.artifact_id)
            cohort = local["cohort_summary"]
            assert cohort["n"] == len(rows) == 36 > 15
            assert cohort["baseline_mean"] == pytest.approx(fmean(r["baseline_pci"] for r in rows))
            assert [p["year"] for p in cohort["historical"]] == [2023, 2024, 2025]
            for t, point in enumerate(cohort["yearly"]):
                assert point["n"] == 36 and point["year"] == 2026+t
                assert point["mean"] == pytest.approx(fmean(r["yearly"][t]["pci"] for r in rows))
                if h == 1:
                    assert point["min"] == min(r["yearly"][t]["pci_min"] for r in rows)
                    assert point["max"] == max(r["yearly"][t]["pci_max"] for r in rows)
                else:
                    assert set(point) == {"year", "n", "mean"}
                assert all("observed_habit_mean" not in r["yearly"][t] for r in rows)
            d = local["jump_diagnostics"]
            assert d["natural_decay_mean"] == pytest.approx(cohort["yearly"][0]["mean"])
            assert d["habit_natural_gap"] == pytest.approx(d["natural_decay_mean"] - d["observed_habit_mean"])
            assert d["monotonic_violations"] == local["monotonic_violations"] == 0
            assert ("censored_pairs" in d) == (h > 1)
            public = sanitize_receipt_for_egress(generated)
            assert public.metrics["jump_diagnostics"] == d
            assert public.metrics["cohort_summary"] == cohort
            assert public.metrics["monotonic_violations"] == 0
            assert public == sanitize_receipt_for_egress(public)
            wire = tool_content(public, STATUS_RECEIPT_BYTES)
            assert not any(k in wire for k in ('"route"', '"segment_id"', '"source_file"', '"lane"', '"start_m"'))
            message = dict(role="tool", content=wire)
            _check_egress([message])
            assert not _unsafe_message(message, ())
            assert len(wire.encode()) <= STATUS_RECEIPT_BYTES
    finally:
        registry.jobs.close()


def test_large_forecast_receipt_keeps_the_full_cohort_and_diagnostics_with_a_working_cursor():
    # Six survey years and five full-precision forecasts used to crowd out the project mean.
    cohort = dict(n=1412, baseline_mean=92.34567890123456,
                  historical=[dict(year=y, n=1412, mean=92.34567890123456) for y in range(2020, 2026)],
                  yearly=[dict(year=2025+t, n=1412, mean=92.34567890123456-t) for t in range(1, 6)])
    d = dict(natural_decay_primary=True, monotonic_violations=0, n_pairs=7132, jump_threshold=2.,
             untreated_retention_rate=.612345678912345, ipcw_ess=4391.123456789111, ipcw_fit_n=5009,
             ipcw_max_weight=1.85123456789, ipcw_loss_shift=.432156789123456,
             censored_pairs=2123, non_jump_retention_rate=5009/7132, historical_jump_rate=.387654321087655,
             implicit_recovery_rate=2123/7132, implicit_recovery_mean_gain=7.234567891234567,
             predicted_jump_propensity_mean=.491234567891234, observed_habit_mean=93.43214567891234,
             natural_decay_mean=cohort["yearly"][0]["mean"], habit_natural_gap=-2.08646677767778,
             small_positive_noise_rate=.387654321087655-2123/7132, measurement_noise_std=1.123456789123456)
    m = dict(as_of_year=2025, horizon_years=5, metric="PCI", total_segments=1416, forecastable_segments=1412,
             valid_values=7060, missing_baseline_segments=4, selected_model="appendix_c_modified_s_age",
             forecast_release_version="v3_4", data_status="local_pairs", data_maturity_tier="L3_multi_year_adaptive",
             feature_tier="tier_2_engineering", training_pairs=7132, cache_hit=True, advisory_only=True,
             non_asphalt_excluded=80, quality_blocked_excluded=0, decay_model=None,
             cohort_summary=cohort, jump_diagnostics=d, monotonic_violations=0)
    preview = [dict(segment_id="private", reason=None,
                    yearly=[dict(year=p["year"], pci=p["mean"]) for p in cohort["yearly"]])] * 15
    full = ToolReceipt(ok=True, tool_name="run_performance_forecast", artifact_kind="forecast",
                       artifact_id="art_" + "a"*16, status="partial", summary="", metrics=m, preview=preview,
                       issues=[dict(code="missing_baseline", message="missing_baseline")])
    receipt = bounded_receipt(full, total=1416)
    assert receipt.metrics["cohort_summary"] == cohort and receipt.metrics["jump_diagnostics"] == d
    assert receipt.metrics["monotonic_violations"] == 0
    assert receipt.preview and receipt.pagination.next_args["offset"] == len(receipt.preview)
    wire = tool_content(receipt, STATUS_RECEIPT_BYTES)
    assert len(wire.encode()) <= STATUS_RECEIPT_BYTES and "private" not in wire
    assert receipt == sanitize_receipt_for_egress(receipt)
    assert full.metrics == m and full.preview == preview
    _check_egress([dict(role="tool", content=wire)])


def test_v34_nested_forecast_validator_rejects_unapproved_values_and_forged_history():
    from pavement_knowledge.prediction_v3_4.adaptive_short_term import FULL

    cohort = dict(n=8, baseline_mean=80., historical=[dict(year=2025, mean=80., n=8)],
                  yearly=[dict(year=2026, mean=78., min=72., max=80., n=8)])
    d = dict(natural_decay_primary=True, monotonic_violations=0, untreated_retention_rate=.8,
             ipcw_ess=6.5, ipcw_max_weight=2., ipcw_loss_shift=.4, historical_jump_rate=.2,
             implicit_recovery_rate=.15, implicit_recovery_mean_gain=5., predicted_jump_propensity_mean=.19,
             observed_habit_mean=81., natural_decay_mean=78., habit_natural_gap=-3.,
             small_positive_noise_rate=.05, measurement_noise_std=.6)
    base = ToolReceipt(ok=True, tool_name="run_performance_forecast", artifact_kind="forecast", status="complete",
                       summary="forecast · 8 行 · complete", metrics=dict(
                           as_of_year=2025, horizon_years=1, metric="PCI", total_segments=8, forecastable_segments=8,
                           selected_model=FULL, forecast_release_version="v3_4", data_maturity_tier="L3_multi_year_adaptive",
                           cohort_summary=cohort, jump_diagnostics=d, monotonic_violations=0))
    assert sanitize_receipt_for_egress(base) == base
    for field, bad in [
        ("monotonic_violations", False), ("monotonic_violations", -1),
        ("jump_diagnostics", d | {"route": "private"}), ("jump_diagnostics", d | {"impersonation": 1}),
        ("jump_diagnostics", d | {"predicted_jump_propensity_mean": 1.1}),
        ("jump_diagnostics", d | {"ipcw_ess": True}), ("jump_diagnostics", {"natural_decay_primary": True}),
        ("cohort_summary", cohort | {"n": True}), ("cohort_summary", cohort | {"segment_id": "hidden"}),
        ("cohort_summary", cohort | {"historical": [dict(year=2026, mean=80., n=8)]}),
        ("cohort_summary", cohort | {"yearly": [dict(year=2026, mean=78, n=8, start_m=100)]}),
        ("cohort_summary", cohort | {"yearly": [dict(year=2026, mean=78, n=8, min=79, max=73)]}),
    ]:
        forged = base.model_copy(update={"metrics": base.metrics | {field: bad}})
        assert field not in sanitize_receipt_for_egress(forged).metrics
        message = dict(role="tool", content=forged.model_dump_json())
        with pytest.raises(InferenceError):
            _check_egress([message])
        assert _unsafe_message(message, ())
    for value in (float("nan"), float("inf"), -float("inf")):
        forged = base.model_copy(update={"metrics": base.metrics | {"jump_diagnostics": d | {"ipcw_ess": value}}})
        assert "jump_diagnostics" not in sanitize_receipt_for_egress(forged).metrics


def test_series_uses_only_forecastable_rows_and_valid_distinct_past_years():
    run_panel("""
        import {forecastSeries} from './app/agent_v6/artifact_views.js';
        const rows = [
          {route:'G1', segment_id:'A', as_of_year:2024, historical:[
            {year:2024,rqi:85},{year:2022,rqi:99},{year:2025,rqi:67},{year:2022,rqi:0},
            {year:2021,rqi:null},{year:2020,rqi:''},{year:2019,rqi:'12'},{year:2018,rqi:NaN},
          ], yearly:[{year:2027,rqi:0},{year:2026,rqi:73},{year:2026,rqi:80,rqi_min:65,rqi_max:84}]},
          {segment_id:'B', historical:[{year:2022,rqi:80},{year:2025,rqi:89},{year:2026,rqi:99}],
           yearly:[{year:2026,rqi:90,rqi_min:85,rqi_max:95}]},
          {historical:[{year:2022,rqi:100}], yearly:[{year:2026,rqi:null}]},
        ];
        const s = forecastSeries(rows,'RQI',2025);
        assert.equal(s.originYear,2025);
        assert.deepEqual(s.historicalMean,[
          {year:2022,rqi:40,n:2},{year:2024,rqi:85,n:1},{year:2025,rqi:89,n:1}]);
        assert.deepEqual(s.mean,[{year:2026,rqi:85,n:2},{year:2027,rqi:0,n:1}]);
        assert.deepEqual(s.bounds,[{year:2026,lower:65,upper:95}]);
        assert.equal(s.individual.length,2);
        assert.equal(s.individual[0].segment,'A');
        assert.match(s.individual[0].label,/G1.*A/);
        assert.deepEqual(s.individual[0].historical,[{year:2022,rqi:0},{year:2024,rqi:85}]);
        assert.deepEqual(s.individual[0].points.map(p => p.year),[2026,2027]);
        assert.deepEqual(forecastSeries(rows,'RQI',2023).historicalMean,[{year:2022,rqi:40,n:2}]);
        assert.deepEqual(forecastSeries(rows,'RQI',2027).historicalMean,s.historicalMean);
    """)


def test_legacy_baseline_fallback_requires_a_real_origin_and_never_fills_explicit_gaps():
    run_panel("""
        import {forecastSeries} from './app/agent_v6/artifact_views.js';
        const row = {baseline_pci:0, yearly:[{year:2026,pci:75}]};
        assert.deepEqual(forecastSeries([row]).historicalMean,[]);
        const s = forecastSeries([row, {...row,historical:[],baseline_pci:90},
          ...[null,'',false,Infinity,'87'].map(baseline_pci => ({...row,baseline_pci}))], 'PCI', 2025);
        assert.deepEqual(s.historicalMean,[{year:2025,pci:0,n:1}]);
        const prior = forecastSeries([{...row,as_of_year:2024}]);
        assert.equal(prior.originYear,2024);
        assert.deepEqual(prior.individual[0].historical,[{year:2024,pci:0}]);
    """)


def chart_panel(script):
    run_panel("""
        document.createElementNS = (_, tag) => document.createElement(tag);
        const tags = (node, tag) => node.all().filter(n => n.tag === tag);
        const byClass = (node, name) => node.all().filter(n =>
          (n.attrs.class || n.className || '').split(' ').includes(name));
        const draw = (rows, metric, missing_reasons) => {
          const receipt = {artifact_id:'a', artifact_kind:'forecast', l2_preview:rows, missing_reasons,
            metrics:{metric,as_of_year:2025,horizon_years:rows[0].yearly.length}};
          renderPanel(root,'forecast',{panels:['forecast'],turns:[{turn:1,receipts:[receipt]}]}, {});
          return tags(root,'figure')[0];
        };
        const annual = fig => tags(fig,'tbody')[0].children.map(tr => tr.children.map(td => td.verbatim()));
        const mainPaths = fig => tags(fig,'path').filter(n => n.attrs['stroke-width'] === 3);
    """ + script)


def test_one_year_forecast_bridges_baseline_and_draws_a_capped_range_for_each_metric():
    chart_panel("""
        for (const metric of ['RQI','RDI','SRI','PBI','PQI']) {
          const key = metric.toLowerCase();
          const fig = draw([{segment_id:'A', ['baseline_'+key]:90, yearly:[
            {year:2026,[key]:82,[key+'_min']:76,[key+'_max']:87}]},
            {yearly:[],reason:'missing_baseline'}],metric,{missing_baseline:1});
          assert.ok(!root.text().includes('PCI'));
          const svg = tags(fig,'svg')[0];
          assert.match(svg.text(),/起报年 2025/);
          assert.equal(tags(svg,'rect').length,2);
          assert.ok(tags(svg,'line').some(l => l.attrs.x1 === l.attrs.x2 && l.attrs['stroke-dasharray']));
          const bridge = mainPaths(fig).find(p => p.attrs.stroke === '#d95f02');
          assert.equal(bridge.attrs['stroke-dasharray'],'7 4');
          assert.match(bridge.attrs.d,/^M.*L/);
          const circles = tags(svg,'circle');
          const observed = circles.find(n => n.attrs.fill === '#1d5fa7');
          const predicted = circles.find(n => n.attrs.stroke === '#d95f02');
          assert.equal(observed.attrs.stroke,'#ffffff');
          assert.equal(predicted.attrs.fill,'#ffffff');
          assert.ok(observed.text().includes('历史实测') && observed.text().includes(metric+' 90'));
          assert.ok(predicted.text().includes('模型预测') && predicted.text().includes(metric+' 82'));
          assert.equal(byClass(fig,'forecast-range-cap').length,2);
          assert.equal(byClass(fig,'forecast-envelope').length,0);
          assert.deepEqual(annual(fig),[['2025','历史实测','1','90','基期'],['2026','模型预测','1','82','-8']]);
          assert.ok(tags(fig,'figcaption')[0].text().includes('-8'));
        }
    """)


def test_five_year_curves_scope_and_spotlight_recompute_values_and_bounds():
    chart_panel(r"""
        const rows = Array.from({length:5}, (_,i) => ({
          route:'S1', segment_id:'unit-'+i,
          historical:[{year:2024,pci:96-i},{year:2025,pci:90-i}],
          yearly:Array.from({length:5},(_,j) => ({
            year:2026+j,pci:88-2*i-j,pci_min:80-2*i-j,pci_max:98-i-j})),
        }));
        const fig = draw([...rows,{segment_id:'excluded',yearly:[]}],'PCI');
        const picker = tags(fig,'select')[0];
        assert.equal(picker.children.length,7);
        assert.match(picker.children[0].textContent,/本页均值 \+ 前 4 段/);
        assert.equal(picker.children[1].textContent,'仅看本页均值');
        assert.match(picker.children.at(-1).textContent,/S1.*unit-4/);
        assert.equal(byClass(fig,'forecast-envelope')[0].attrs.fill,'#fed7aa');
        assert.equal(byClass(fig,'forecast-range-cap').length,0);
        assert.ok(mainPaths(fig).some(p => p.attrs.stroke === '#1d5fa7' && !p.attrs['stroke-dasharray']));
        assert.ok(mainPaths(fig).some(p => p.attrs.stroke === '#d95f02' && p.attrs.d.includes('C')));
        const samples = () => tags(fig,'path').filter(p => p.attrs['stroke-width'] < 3);
        assert.equal(samples().filter(p => !p.attrs['stroke-dasharray']).length,4);
        assert.equal(samples().filter(p => p.attrs['stroke-dasharray']).length,8);
        const page = annual(fig);
        assert.deepEqual(page.map(r => r[0]),['2024','2025','2026','2027','2028','2029','2030']);
        assert.deepEqual(page.at(-1),['2030','模型预测','5','80','-8']);
        const select = index => { picker.value = picker.children[index].value; picker.events.change(); };
        select(1);
        assert.deepEqual(annual(fig),page);
        assert.equal(samples().length,0);
        select(6);
        assert.equal(samples().length,0);
        assert.deepEqual(annual(fig)[0],['2024','历史实测','1','92','+6']);
        assert.deepEqual(annual(fig).at(-1),['2030','模型预测','1','76','-10']);
        assert.match(tags(fig,'svg')[0].attrs['aria-label'],/unit-4/);
        assert.ok(tags(fig,'circle').every(n => n.text().includes('unit-4')));
        assert.ok(tags(fig,'figcaption')[0].text().includes('-10'));
        assert.ok(byClass(fig,'forecast-envelope')[0].text().includes('72'));
        select(0);
        assert.deepEqual(annual(fig),page);
    """)


def test_chart_never_draws_across_missing_years_or_invents_a_baseline():
    chart_panel("""
        const years = [{year:2026,pci:71,pci_min:70,pci_max:80},{year:2028,pci:64,pci_min:54,pci_max:74}];
        const fig = draw([{historical:[{year:2022,pci:92},{year:2024,pci:83}],yearly:years}],'PCI');
        assert.equal(tags(fig,'path').length,0);
        assert.equal(byClass(fig,'forecast-range-cap').length,4);
        assert.ok(annual(fig).every(r => r.at(-1) === '—'));
        const empty = draw([{yearly:[{year:2026,pci:0}]}],'PCI');
        assert.equal(byClass(empty,'legend-history').length,0);
        assert.ok(!tags(empty,'svg')[0].text().includes('起报年'));
        assert.deepEqual(annual(empty),[['2026','模型预测','1','0','—']]);
    """)


def test_cohort_is_the_default_and_habit_reference_stays_on_the_one_year_project_view():
    chart_panel(r"""
        const yearly = [{year:2026,mean:86,min:74,max:90,n:60}];
        const cohort_summary = {n:60,baseline_mean:90,historical:[
          {year:2024,mean:91,n:56},{year:2025,mean:90,n:60}],yearly};
        const jump_diagnostics = {natural_decay_primary:true,n_pairs:200,jump_threshold:2,
          untreated_retention_rate:.6,ipcw_ess:95.25,ipcw_max_weight:4,ipcw_loss_shift:.75,
          historical_jump_rate:.4,implicit_recovery_rate:.35,implicit_recovery_mean_gain:12,
          predicted_jump_propensity_mean:.28,observed_habit_mean:92,natural_decay_mean:86,
          habit_natural_gap:-6,small_positive_noise_rate:.05,measurement_noise_std:.55};
        const rows = Array.from({length:15},(_,i)=>({segment_id:'s'+i,baseline_pci:55,
          historical:[{year:2025,pci:55}],yearly:[{year:2026,pci:52}]}));
        const metrics = {metric:'PCI',forecast_release_version:'v3_4',as_of_year:2025,horizon_years:1,
          selected_model:'regional_three_state_v3_4',
          total_segments:62,forecastable_segments:60,valid_values:60,missing_baseline_segments:2,
          cohort_summary,jump_diagnostics,monotonic_violations:0};
        function display(items) {
          const receipt = {artifact_id:'a',artifact_kind:'forecast',l2_preview:items,metrics};
          renderPanel(root,'forecast',{panels:['forecast'],turns:[{turn:1,receipts:[receipt]}]}, {});
          return tags(root,'figure')[0];
        }
        const fig = display(rows), picker = tags(fig,'select')[0];
        assert.deepEqual(picker.children.slice(0,3).map(n=>n.textContent),
          ['全项目均值（共 60 段）','本页均值 + 前 4 段','仅看本页均值']);
        assert.equal(picker.value,'cohort');
        assert.deepEqual(annual(fig).at(-1),['2026','模型预测','60','86','-4']);
        assert.match(tags(fig,'svg')[0].attrs['aria-label'],/全项目均值/);
        assert.equal(byClass(fig,'forecast-range-cap').length,2);
        assert.match(byClass(fig,'forecast-habit')[0].text(),/往年习惯参考.*92/);
        assert.match(byClass(fig,'legend-habit')[0].text(),/往年习惯参考.*92/);
        assert.ok(mainPaths(fig).some(p => p.attrs.stroke === '#d95f02' && p.attrs['stroke-dasharray']));
        assert.match(root.text(),/全项目基期均值.*90.*末年无养护均值.*86.*较基期 -4 分/);
        assert.match(root.text(),/P3.4 · IPCW 无养护自然衰减/);
        assert.equal(byClass(root,'kpi').length,3);
        assert.match(root.text(),/预测值 60 个.*缺少基期 2 段/);
        const [card] = byClass(root,'jump-diagnostics');
        assert.match(card.text(),/无养护自然衰减与历史回升诊断/);
        assert.match(card.text(),/IPCW 纠偏.*60%.*有效样本量.*最大权重 4.*\+0.75.*违反 0 次/);
        assert.match(card.text(),/隐性养护候选.*40%.*35%.*12 分.*预测回升概率 28%/);
        assert.match(card.text(),/往年习惯 92.*无养护 86.*-6 分/);
        assert.match(card.text(),/测量噪声.*5%.*0.55 分/);
        assert.ok(card.text().includes('历史评分回升仅作逆概率纠偏与隐性养护候选诊断，不等同于已确认施工记录或因果养护净效应'));
        for (const [index,n] of [[1,15],[2,15],[3,1],[0,60]]) {
          picker.value = picker.children[index].value;
          picker.events.change();
          assert.equal(annual(fig).at(-1)[2],String(n));
          assert.equal(annual(fig).at(-1)[3],index ? '52' : '86');
          assert.equal(byClass(fig,'forecast-habit').length,index ? 0 : 1);
          assert.equal(byClass(fig,'legend-habit').length,index ? 0 : 1);
        }
        // An incomplete page must not hide the available project series.
        const empty = display([{reason:'missing_baseline',yearly:[]}]);
        assert.equal(tags(empty,'select')[0].children.length,1);
        assert.equal(annual(empty).at(-1)[3],'86');
        // Wide segment intervals must not obscure either mean, even when they coincide.
        Object.assign(yearly[0],{min:0,max:100});
        Object.assign(jump_diagnostics,{observed_habit_mean:86,habit_natural_gap:0});
        const near=display(rows), guide=byClass(near,'forecast-habit-guide')[0].attrs;
        assert.match(byClass(near,'legend-band')[0].text(),/各段预测区间包络/);
        assert.equal(guide.y1,guide.y2);
        assert.ok(guide.x2-tags(near,'circle').find(n=>n.attrs.stroke==='#d95f02').attrs.cx>=14);
        metrics.horizon_years=2;
        yearly.push({year:2027,n:60,mean:84});
        assert.equal(byClass(display(rows),'forecast-habit').length,0);
    """)


def test_decision_trajectory_scope_metric_treatment_jump_and_redecay():
    chart_panel(r"""
        import {buildDecisionTrajectoryChart,decisionTrajectorySeries} from './app/agent_v6/artifact_views.js';
        const years=[2026,2027,2028];
        const track=(id,change)=>({route_id:'G1',segment_id:id,direction:'上行',lane:'1',scheduled_year:2027,
          scheduled_method_name:'薄层罩面',baseline_pci:70,baseline_pqi:78,
          yearly:years.map((year,i)=>({year,natural_pci:68-2*i,natural_pqi:77-i,
            post_pci:[68,93,88][i]-change,post_pqi:[77,90,87][i]-change,
            action_name:i===1?'薄层罩面':'无需养护',spend_yuan:i===1?32000:0}))});
        const mean=(change)=>({baseline_pci:70,baseline_pqi:78,yearly:track('mean',0).yearly.map((p,i)=>({
          ...p,post_pqi:p.post_pqi-(i ? change : 0),post_pci:p.post_pci-(i ? change : 0),
          treated_units:i===1?8:0,treated_km:i===1?2.2:0}))});
        const sample=track('跨页样本',0), page=track('本页样本',1);
        const summary={years,as_of_year:2025,total_units:94,treated_units:8,
          all:mean(6),treated_only:mean(2),treated_samples:[sample]};
        const view={trajectory_summary:summary,unit_schedule:[sample,page,{segment_id:'未安排',yearly:[]}]};
        assert.deepEqual(decisionTrajectorySeries(view,'PCI',sample).yearly.map(p=>p.gain),[0,27,24]);
        const fig=buildDecisionTrajectoryChart(view);
        const picker=byClass(fig,'trajectory-scope')[0];
        assert.equal(picker.children.length,4);
        assert.deepEqual(picker.children.slice(0,2).map(n=>n.textContent),
          ['当前筛选全网均值（共 94 段）','已安排养护路段均值（8 段）']);
        assert.match(picker.children[2].textContent,/跨页样本/);
        assert.match(picker.children[3].textContent,/本页样本/);
        const [pqi,pci]=byClass(fig,'trajectory-metric');
        assert.equal(pqi.attrs['aria-pressed'],'true');
        assert.deepEqual(annual(fig)[1],['2027','76','84','+8','2.2 km']);
        assert.match(fig.text(),/现状基期.*无养护自然衰减.*实施方案（实施年跃升 \+ 新基线再衰减）/);
        assert.equal(byClass(fig,'trajectory-base').length,1);
        assert.equal(byClass(fig,'trajectory-jump').length,0);
        assert.equal(byClass(fig,'trajectory-gain').length,1);
        assert.ok(byClass(fig,'trajectory-natural')[0].attrs['stroke-dasharray']);
        assert.ok(!byClass(fig,'trajectory-post')[0].attrs['stroke-dasharray']);
        assert.ok(+byClass(fig,'trajectory-gain')[0].attrs['fill-opacity'] < 1);
        const pick=i=>{picker.value=picker.children[i].value;picker.events.change();};
        pick(1);
        assert.deepEqual(annual(fig)[1],['2027','76','88','+12','2.2 km']);
        pci.events.click();
        assert.equal(pci.attrs['aria-pressed'],'true');
        assert.deepEqual(annual(fig)[1],['2027','66','91','+25','2.2 km']);
        pick(2);
        assert.deepEqual(annual(fig),[['2026','68','68','0','—'],['2027','66','93','+27','薄层罩面'],
          ['2028','64','88','+24','—']]);
        const jump=byClass(fig,'trajectory-jump')[0].attrs;
        assert.equal(jump.x1,jump.x2);
        assert.ok(jump.y1>jump.y2);
        assert.equal(jump.x1,byClass(fig,'trajectory-guide')[0].attrs.x1);
        assert.match(byClass(fig,'trajectory-annotation')[0].text(),/2027年 · 薄层罩面 \+27分/);
        const post=byClass(fig,'trajectory-post')[0].attrs.d.split(/ M| L|M/).filter(Boolean)
          .map(x=>x.split(' ').map(Number));
        assert.equal(post.at(-3)[0],post.at(-2)[0]); // vertical jump exactly at treatment
        assert.ok(post.at(-3)[1]>post.at(-2)[1] && post.at(-2)[1]<post.at(-1)[1]);
        pqi.events.click();
        assert.match(byClass(fig,'trajectory-annotation')[0].text(),/\+14分/);
        pick(3);
        assert.match(tags(fig,'svg')[0].attrs['aria-label'],/本页样本/);
        assert.equal(annual(fig)[1][3],'+13');
        pick(0);
        assert.equal(byClass(fig,'trajectory-guide').length,0);
        assert.equal(byClass(fig,'trajectory-annotation').length,0);
        assert.ok(!fig.all().some(n=>Object.hasOwn(n.attrs,'style')));
    """)


def test_decision_trajectory_refreshes_on_filter_and_preserves_legacy_and_missing_years():
    chart_panel(r"""
        import {buildDecisionTrajectoryChart} from './app/agent_v6/artifact_views.js';
        const yearly=[{year:2026,natural_pci:65,post_pci:85},{year:2027,natural_pci:null,post_pci:null},
          {year:2028,natural_pci:60,post_pci:76}];
        const unit={route_id:'G1',segment_id:'A',baseline_pci:66,scheduled_year:2026,
          scheduled_method_name:'<img src=x>',yearly};
        const summary={as_of_year:2025,total_units:42,treated_units:1,all:{baseline_pci:66,yearly},
          treated_only:{baseline_pci:66,yearly},treated_samples:[unit]};
        const view={years:[2026,2027,2028],total:42,yearly_panel:[],unit_schedule:[unit],trajectory_summary:summary};
        const receipt={artifact_id:'a',artifact_kind:'plan',metrics:{decision_version:'v4_1',horizon_years:3},
          l2_preview:[],l2_rows:42};
        const api={templateView:async (_,q)=>q.treated_only ?
          {...view,total:1,trajectory_summary:{...summary,total_units:1}}:view};
        renderPanel(root,'plan_compare',{panels:['plan_compare'],turns:[{turn:1,receipts:[receipt]}]},api);
        await new Promise(ok=>setImmediate(ok));
        const chart=()=>byClass(root,'decision-trajectory')[0];
        assert.match(chart().text(),/当前筛选全网均值（共 42 段）/);
        const [pqi,pci]=byClass(chart(),'trajectory-metric');
        assert.equal(pqi.disabled,true);
        assert.equal(pci.attrs['aria-pressed'],'true');
        assert.deepEqual(annual(chart())[1],['2027','—','—','—','—']);
        assert.equal(byClass(chart(),'trajectory-natural')[0].attrs.d.split(' L').length,2);
        const toggle=root.all().find(n=>n.type==='checkbox');
        toggle.checked=true;
        toggle.events.change();
        await new Promise(ok=>setImmediate(ok));
        assert.match(chart().text(),/当前筛选全网均值（共 1 段）/);
        const picker=byClass(chart(),'trajectory-scope')[0];
        picker.value=picker.children[2].value;
        picker.events.change();
        assert.equal(tags(root,'img').length,0);
        assert.ok(chart().text().includes('<img src=x>'));
        assert.ok(!chart().text().includes('NaN'));
        const old=buildDecisionTrajectoryChart({unit_schedule:[{...unit,yearly:[{year:2026,post_pci:98}]}]});
        assert.equal(tags(old,'svg').length,0);
        assert.match(old.text(),/缺少可配对/);
    """)
