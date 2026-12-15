"""Repeatable checks for the offline UI and the immutability of its inputs."""
from collections import Counter
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
from threading import Thread
import time

import numpy as np
import uvicorn

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import published_path, release_path
from pavement_knowledge.prediction_v3_1.integrity import protect
from . import ROOT

UI = ROOT / "app/research_v2"
OUTPUT = ROOT / "results/research/ui_audit_v3"


def contrast(foreground, background):
    def luminance(color):
        values = [int(color[i:i+2], 16) / 255 for i in (1, 3, 5)]
        linear = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in values]
        return sum(c * w for c, w in zip(linear, (.2126, .7152, .0722)))
    low, high = sorted(map(luminance, [foreground, background]))
    return (high + .05) / (low + .05)


def palette_audit():
    css = (UI / "styles/tokens.css").read_text()
    tokens = dict(re.findall(r"--([\w-]+)\s*:\s*(#[\da-fA-F]{6})\s*;", css))
    pairs = []

    def check(fg, bg, threshold, kind):
        color, backdrop = tokens.get(fg, fg), tokens.get(bg, bg)
        ratio = contrast(color, backdrop)
        pairs.append(dict(foreground=fg, background=bg, colors=[color, backdrop], kind=kind,
                          ratio=round(ratio, 5), minimum=threshold, passed=ratio >= threshold))

    for key in sorted(tokens):
        if key == "text-inverse":
            for bg in ["text-primary", "text-brand", "#47675e", "#524963"]:
                check(key, bg, 4.5, "inverse_text")
        elif key.startswith(("ui-", "text-")):
            for bg in sorted(x for x in tokens if x.startswith("bg-")):
                ui = key.startswith("ui-")
                check(key, bg, 3. if ui else 4.5, "control" if ui else "normal_text")
    from .repository import settings
    for color in settings()["palette"]["treatments"] + ["#526e81", "#975000", "#47675e", "#524963"]:
        check(color, "bg-surface", 3., "chart_mark")
    # Container dividers are decorative and never the boundary of a control.
    if not pairs or set(tokens) - {"line"} - {k for p in pairs for k in [p["foreground"], p["background"]]}:
        raise ValueError("Unclassified palette token")
    return dict(standard="WCAG 2.2 AA", method="sRGB relative luminance; pre-rounding comparison",
                tokens=tokens, pairs=pairs, passed=all(p["passed"] for p in pairs),
                decorative_only=["line"], prior_muted_on_white=round(contrast("#6b7c77", "#ffffff"), 5))


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}
        self.resources = []

    def handle_starttag(self, tag, attributes):
        props = dict(attributes)
        if "id" in props:
            if props["id"] in self.elements:
                raise ValueError("Duplicate document ID")
            self.elements[props["id"]] = props
        if tag in ("script", "link", "img"):
            self.resources.append(props.get("src", props.get("href", "")))


def markup_audit():
    html = (UI / "index.html").read_text()
    parser = Markup()
    parser.feed(html)
    modal = parser.elements["drawer"]
    js = "\n".join(p.read_text() for p in sorted((UI / "js").glob("*.js")))
    drawer = (UI / "js/ledger_drawer.js").read_text()
    return dict(dialog=modal.get("role") == "dialog" and modal.get("aria-modal") == "true"
                       and modal.get("aria-labelledby") in parser.elements,
                escape="Escape" in drawer and "dialog.close()" in drawer,
                keyboard_trap=all(x in drawer for x in ("keydown", "Tab", "shiftKey", "first.focus()", "last.focus()")),
                restoration="opener?.focus(" in drawer, grid=parser.elements["unit-grid"].get("role") == "grid"
                and all(x in js for x in ("aria-selected", "ArrowUp", "ArrowDown", "Home", "End", "Enter")),
                no_conversation=not re.search(r"chat|llm|agent|对话|聊天|智能体|textarea|contenteditable", html+js, re.I),
                offline=all(url.startswith("./") and (UI / url).is_file() for url in parser.resources)
                and "https://" not in js and not re.search(r"@import|url\(", (UI / "styles/workbench.css").read_text()),
                exports=all("export-" + key in parser.elements for key in ("strip", "forecast", "screening", "rank", "plan")))


def _drift(records, resolve):
    changed = []
    for name, expected in records.items():
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError(f"Not a project-relative name: {name}")
        path = resolve(ROOT, name)
        if not path.is_file() or sha256(path) != expected:
            changed.append(name)
    return changed


def seals(before, *, historical=False, published=False):
    """User snapshots check live files. Archived snapshots check their own release."""
    guard = protect()
    resolve = published_path if published else Path.joinpath
    result = dict(core=guard["core"]["manifests"], frontend=guard["frontend"], additional=guard["additional"],
                  before_sha256=before, drift=_drift(before, release_path if historical else resolve))
    for phase in ("knowledge_v4_1", "prediction_v3_1", "decision_v3"):
        path = ROOT / "results/research" / phase / "manifest.json"
        doc = json.loads(path.read_text())
        records = dict(doc["protected"].get("inputs_sha256", {}))
        for key in ("inputs_sha256", "code_sha256", "tests_sha256"):
            records.update(doc.get(key, {}))
        base = Path() if doc.get("phase") == "B" else path.parent.relative_to(ROOT)
        records.update({str(base / k): v for k, v in doc["outputs_sha256"].items()})
        drift = _drift(records, published_path)
        if doc.get("drift") or doc["protected"].get("drift"):
            drift.append(str(path.relative_to(ROOT)))
        result[phase] = dict(sha256=sha256(path), checked=len(records), drift=drift)
        result["drift"].extend(drift)
    if result["drift"]:
        raise RuntimeError(result["drift"])
    return result


def reconcile(repo):
    """Replay the figures against the original local releases independently of the HTTP projections."""
    from pavement_knowledge.decision_v3.network_decision_adapter import local_network
    from pavement_knowledge.decision_v3.smaa_full_archive import run_smaa
    from .repository import _forecast, _records

    cfg = repo.decision
    pool = local_network(cfg).select(scenario="Scenario-Block-Clean")
    reference = run_smaa(pool.candidates, cfg)
    differences = {}
    for regime, matrix in reference.matrices.items():
        diff = matrix - repo.clean_archive.matrices[regime]
        if not diff.eq(0).all(axis=None):
            raise ValueError(f"Mismatch in block-clean ranking: {regime}")
        differences[regime] = float(diff.abs().to_numpy().max())
    for budget, (strategy, choices) in repo.legacy_choices.items():
        rows = repo.units.loc[repo.units.index.isin(choices)]
        isolated = ((rows.end_m-rows.start_m-100).abs().lt(1e-6)
                    & ~rows.predecessor_id.isin(choices) & ~rows.successor_id.isin(choices))
        baseline = repo.legacy[repo.legacy.budget_yuan.eq(budget) & repo.legacy.strategy.eq(strategy)]
        if len(rows) != len(choices) or isolated.sum() != baseline.isolated_100m.item():
            raise ValueError(f"Mismatch in frozen legacy selections: {budget}")
    options = repo.lcca.set_index(["segment_id", "treatment_id"]).sort_index()
    for key, plan in repo.plans.items():
        choices = repo.selections[key]
        pairs = [(sid, row["treatment_id"]) for sid, row in choices.items()]
        selected = options.loc[pairs]
        setups = {choices[sid]["section_id"]: options.at[(sid, tid), "setup_yuan"] for sid, tid in pairs}
        shares = Counter(tid for _, tid in pairs)
        if (abs(selected.var_cost_yuan.sum() + sum(setups.values()) - plan["total_cost_yuan"]) > 1e-6
                or abs(selected.length_m.sum() - plan["awarded_length_m"]) > 1e-6
                or any(abs(plan["share_"+tid] - n/len(pairs)) > 1e-10 for tid, n in shares.items())):
            raise ValueError(f"Mismatch in construction costs, lengths or shares: {key}")
    counts = Counter()
    for prefix in ("pci_standard", "pqi"):
        cols = [c for c in repo.forecasts if c == "input_mode" or c.startswith((prefix+"_q", prefix+"_conformal_"))]
        for row in _records(repo.forecasts[cols]):
            forecast = _forecast(row, prefix)
            if not forecast and prefix == "pqi" and row["input_mode"] == "pci_fallback":
                continue
            if (not forecast or len(forecast["dots"]) != 20 or not np.isfinite(forecast["dots"]).all()
                    or forecast["lo"] > forecast["hi"]):
                raise ValueError(f"Invalid dotplot: {prefix}")
            counts[prefix] += 1
    for sid, rows in repo.matrix.groupby(level=0, sort=False):
        facts = json.loads(rows.screening_inputs.iloc[0])
        events, expected = [], set()
        for row in rows.itertuples(index=False):
            screened = repo.evidence.engine.screen(row.treatment_id, facts)
            if (screened.region != row.region or screened.l2_verified != row.l2_verified
                    or any(abs(getattr(screened, k) - getattr(row, k)) > 1e-12
                           for k in ("Bel_hard", "Pl_hard", "S_adv", "Bel_eff"))):
                raise ValueError(f"Mismatch in observed screening: {sid}")
            item = {key: json.loads(getattr(row, key)) for key in
                    ("obstacles", "pretreatment_codes", "advisory_deviations")}
            events.append(dict(treatment_id=row.treatment_id, **item))
            expected.update((row.treatment_id, e["rule_id"]) for e in item["obstacles"] + item["advisory_deviations"]
                            if e["rule_id"] != row.treatment_id)
            counts["screening"] += 1
        evidence = repo.evidence.provenance(events, facts, rows.iloc[0])
        triggered = {(rule["treatment_id"], rule["rule_id"]) for rule in evidence["triggered_rules"]}
        if (not evidence["source_record_ids"] or not (triggered or evidence["screening_rules"])
                or expected - triggered or sid not in repo.sources):
            raise ValueError(f"Unbound observation or rule: {sid}")
        counts["provenance_units"] += 1
        counts["units_with_events"] += bool(triggered)
        counts["triggered_rules"] += len(triggered)
    return dict(counts, isolated_replays=len(repo.legacy_choices), plan_replays=len(repo.plans),
                clean_smaa_max_diff=differences)


def browser_audit(repository=None):
    node = shutil.which("node")
    if not node:
        for path in [Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node",
                     Path("/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node")]:
            if path.is_file():
                node = str(path)
                break
    if not node:
        return {"status": "node_unavailable", "syntax": [], "checks": []}
    scripts = sorted((UI / "js").glob("*.js"))
    for script in scripts:
        subprocess.run([node, "--input-type=module", "--check"], input=script.read_bytes(), check=True)
    from .api import create_research_v3_app
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_research_v3_app(repository=repository)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            while not server.started:
                if not thread.is_alive():
                    raise RuntimeError("Audit server failed to start")
                time.sleep(.02)
            completed = subprocess.run([node, str(ROOT / "tests/research_v3_ui/render_smoke.mjs"),
                                        f"http://127.0.0.1:{port}/research_v2/"],
                                       check=True, stdout=subprocess.PIPE, text=True, timeout=120)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    return dict(status="passed", syntax=[p.name for p in scripts]) | json.loads(completed.stdout)
