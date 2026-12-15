"""Rebuild isolated feature artifacts. No fitting or scoring here."""
import json
from pathlib import Path

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction_v2 import CFG, CONFIG, DATA, ROOT
from pavement_knowledge.prediction_v2.panel_v2 import build


def main():
    if not verify_all_protected_manifests(ROOT)["all_intact"]:
        raise RuntimeError("Protected input drift")
    DATA.mkdir(parents=True, exist_ok=True)
    panel, snapshot, cases, audit = build()
    files = {"asphalt_panel_v2": panel, "operational_features_2025": snapshot, "p6_registry": cases}
    for name, frame in files.items():
        frame.to_parquet(DATA / f"{name}.parquet", index=False, compression="zstd")
    paths = [ROOT / CFG[k] for k in ("database", "cases", "reference_panel")]
    paths += [CONFIG, Path(__file__), ROOT/"src/pavement_knowledge/prediction_v2/panel_v2.py",
              ROOT/"src/pavement_knowledge/prediction_v2/__init__.py",
              ROOT/"src/pavement_knowledge/prediction/panel_builder.py",
              ROOT/"src/pavement_knowledge/prediction/normative.py"]
    paths.extend(DATA / f"{name}.parquet" for name in files)
    manifest = dict(audit=audit, sha256={str(p.relative_to(ROOT)): sha256(p) for p in paths},
                    protected=verify_all_protected_manifests(ROOT))
    if not manifest["protected"]["all_intact"]:
        raise RuntimeError("Protected input drift")
    (DATA/"panel_manifest_v2.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    print(audit)


if __name__ == "__main__":
    main()
