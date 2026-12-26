"""Engineer-facing Agent V6 sidebar defaults and additive UI polish seal."""
import json
import re
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "app/agent_v6"
V6_5_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_5_sha256.json"
V6_5_SHA256 = "fc1729ab331f7d2d3304e198302d4f02432a81a3f9ac81fdb81338e57a3887f4"
UI_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_ui_polish_sha256.json"
CHANGED_UI = {
    "app/agent_v6/app.js",
    "app/agent_v6/index.html",
    "app/agent_v6/styles.css",
}
ADDED_ASSETS = {
    "tests/agent_v6/test_ui_engineer_view.py",
}


def test_sidebar_folds_research_controls_and_defaults_to_v4():
    html = (UI / "index.html").read_text(encoding="utf-8")
    match = re.search(
        r'<details id="research-advanced" class="sidebar-advanced">(.*?)</details>',
        html,
        re.S,
    )
    assert match is not None
    assert "open" not in match.group(0).split(">", 1)[0]
    inner = match.group(1)
    assert "<summary>科研对照与高级选项</summary>" in inner
    assert 'id="stack-profile"' in inner
    assert 'id="research-summary"' in inner
    assert 'id="stack-help"' in inner
    assert '<option value="research_v4" selected>研究组合 V4</option>' in inner
    assert 'id="new-session"' in html
    assert html.index('id="new-session"') < html.index('id="research-advanced"')


def test_app_js_hides_raw_hashes_and_defaults_new_session_to_research_v4():
    source = (UI / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source
    assert not re.search(r'''\.style\b|setAttribute\(["']style|style\s*=''', source)
    show_project = re.search(r"function showProject\(\) \{(.*?)\n\}", source, re.S)
    assert show_project is not None
    body = show_project.group(1)
    assert '"数据版本"' not in body
    assert "data_version" not in body
    assert '"数据状态"' in body
    assert '"已叠加更新"' in body
    assert '"已就绪"' in body
    assert '"自定义参数"' in body
    assert 'function showStack(profile = "research_v4")' in source
    assert 'showStack("research_v4");' in source
    assert 'showStack(state.snapshot.session.stack_profile || "legacy");' in source


def test_styles_suppress_webkit_double_chevron_and_style_advanced_disclosure():
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert "-webkit-appearance: none;" in css
    assert ".sidebar-advanced > summary" in css
    assert ".sidebar-advanced[open]" in css


def test_ui_polish_lock_chains_strictly_over_v6_5():
    previous = json.loads((ROOT / V6_5_LOCK).read_bytes())
    current = json.loads((ROOT / UI_LOCK).read_bytes())
    before, after = previous["active"], current["active"]
    assert len(before) == 808
    assert len(after) == 810
    assert manifests.sha256(ROOT / V6_5_LOCK) == V6_5_SHA256 == after[V6_5_LOCK]
    assert before.keys() <= after.keys()
    assert {k: v for k, v in previous.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    assert not {UI_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    changed = {name for name, pin in before.items() if after[name] != pin}
    assert changed == CHANGED_UI
    assert after.keys() - before.keys() == ADDED_ASSETS | {V6_5_LOCK}
    if manifests.LOCK == UI_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        for name in CHANGED_UI | ADDED_ASSETS:
            assert manifests.sha256(ROOT / name) == after[name]


@pytest.mark.parametrize("name", [V6_5_LOCK, *sorted(CHANGED_UI | ADDED_ASSETS)])
def test_ui_polish_lock_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
