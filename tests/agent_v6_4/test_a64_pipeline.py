"""Run Module F in isolation against byte-for-byte copies of its O2 inputs."""
import csv
import json
from shutil import copyfile
from xml.etree import ElementTree

from PIL import Image
import pytest

from pavement_knowledge.core.hashing import sha256
from scripts.agent_v6_4 import run_agent_v6_4 as pipeline

STEMS = ("fig_a64_1_real_benchmark_diagnosis", "fig_a64_2_four_layer_ablation_and_blockers",
         "fig_a64_3_domain_orchestration_and_gate", "fig_a64_4_evolution_closure_and_exp99")
LIVE = "2026-12-24 历史 Qwen4 实测"
OFFLINE = "offline_deterministic 离线确定性评测"


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    out = tmp_path_factory.mktemp("a64-figures")
    (out / "tables").mkdir()
    source = pipeline.OUT / "tables"
    original = json.loads((source / "provenance.json").read_bytes())["outputs_sha256"]
    original["provenance.json"] = pipeline.O2_SHA256
    for name in original:
        copyfile(source / name, out / "tables" / name)
    before = {name: (out / "tables" / name).stat().st_mtime_ns for name in original}
    manifest = pipeline.run(out)
    assert pipeline.run(out, verify_only=True) == manifest
    assert before == {name: (out / "tables" / name).stat().st_mtime_ns for name in original}
    assert original == {name: sha256(out / "tables" / name) for name in original}
    return out, manifest


def test_inventory_and_determinism(release):
    out, doc = release
    expected = pipeline.manifests.LOCK == pipeline.A64_LOCK and not pipeline.manifests.verify_mainline(pipeline.ROOT)["drift"]
    assert doc["registered_mainline_release"] is expected and doc["mainline_lock"] == pipeline.manifests.LOCK
    assert doc["execution_mode"] == "offline_deterministic" and doc["history_execution_mode"] == "historical_live_qwen4_2026-12-24"
    assert doc["no_external_llm_claimed_for_offline_runs"] is True and doc["external_calls"] == 0
    assert doc["legacy"]["tool_count"] == 19 and doc["legacy"]["prefix_sha256"] == pipeline.PREFIX
    for key in ("inputs_sha256", "code_sha256", "config_sha256"):
        assert doc[key] and all(sha256(pipeline.ROOT / name) == value for name, value in doc[key].items())
    assert "scripts/agent_v6_4/run_agent_v6_4.py" in doc["code_sha256"]
    assert "src/pavement_knowledge/agent_v6_4/figures_v6_4.py" in doc["code_sha256"]
    assert "configs/agent_v6_4/eval/unified_4layer_tasks.json" in doc["config_sha256"]
    assert doc["outputs_sha256"] == {str(p.relative_to(out)): sha256(p) for p in out.rglob("*")
                                     if p.is_file() and p.name != "manifest.json"}
    original = (out / "manifest.json").read_bytes()
    assert pipeline.run(out) == doc and (out / "manifest.json").read_bytes() == original


def test_figure_geometry_and_separate_modes(release):
    out, doc = release
    audit = json.loads((out / "figure_validation.json").read_bytes())
    assert audit["font"] == "PingFang SC" and audit["png_dpi"] == 600 and audit["svg_fonttype"] == "path"
    assert set(audit["figures"]) == set(STEMS)
    assert {p.name for p in (out / "figures").iterdir()} == {f"{s}.{ext}" for s in STEMS for ext in ("png", "svg")}
    assert audit["totals"]["labels_checked"] == sum(r["labels_checked"] for r in audit["figures"].values())
    for i, stem in enumerate(STEMS):
        record = audit["figures"][stem]
        expected, other = (LIVE, OFFLINE) if i == 0 else (OFFLINE, LIVE)
        assert record["labels_checked"] > 0 and record["label"] == expected
        for key in ("overlaps", "out_of_bounds", "embedded_bitmaps"):
            assert record[key] == audit["totals"][key] == 0
        png, svg = (out / "figures" / f"{stem}.{ext}" for ext in ("png", "svg"))
        assert sha256(png) == record["png_sha256"] and sha256(svg) == record["svg_sha256"]
        with Image.open(png) as image:
            assert list(image.size) == record["pixels"] == [7440, 4500]
            assert image.info["dpi"] == pytest.approx((600, 600), abs=.01)
            assert image.info["Description"] == expected
            image.verify()
        tags = [node.tag.split("}")[-1] for node in ElementTree.parse(svg).iter()]
        assert "image" not in tags and "text" not in tags and tags.count("path") == record["svg_paths"] > 0
        content = svg.read_text()
        assert f"<!-- {expected} -->" in content and other not in content
    report = (out / "agent_v6_4_report.md").read_text()
    flag = str(doc["registered_mainline_release"]).lower()
    assert LIVE in report and OFFLINE in report and f"registered_mainline_release={flag}" in report


def test_historical_supplement_and_source_discrepancy(release):
    out, _ = release
    with (out / pipeline.LEVEL_TABLE).open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 9
    for version, major, den, blockers in (("V63_R01", [10, 4, 0], [25, 38, 37], 4),
                                          ("V64_R01", [15, 10, 6], [25, 39, 36], 7),
                                          ("V65_R01", [15, 6, 4], [26, 39, 35], 4)):
        group = [r for r in rows if r["batch"] == version]
        assert [r["level"] for r in group] == ["L1", "L2", "L3"]
        assert [int(r["major"]) for r in group] == major
        assert [int(r["n"]) for r in group] == den
        assert sum(int(r["blockers"]) for r in group) == blockers
    assert "交付复核 0，运行核验 1" in (out / "figures" / (STEMS[0] + ".svg")).read_text()


def test_tamper_rejection_and_read_only_verification(release):
    out, _ = release
    for name in ("tables/provenance.json", "tables/ablation_5arm.csv", pipeline.LEVEL_TABLE,
                 "figure_validation.json", f"figures/{STEMS[3]}.svg"):
        path = out / name
        saved = path.read_bytes()
        try:
            path.write_bytes(saved + b" ")
            with pytest.raises(ValueError, match="SHA-256 mismatch"):
                pipeline.run(out, verify_only=True)
            assert path.read_bytes() == saved + b" "
        finally:
            path.write_bytes(saved)
