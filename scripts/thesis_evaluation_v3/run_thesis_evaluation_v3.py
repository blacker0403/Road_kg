"""Offline Phase E. Build two independent releases, verify all seals, publish only identical bytes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.staging import staging_root
from pavement_knowledge.prediction_v3_1.integrity import write_json
from pavement_knowledge.thesis_evaluation_v3 import ROOT, protocol
from pavement_knowledge.thesis_evaluation_v3.integrity import frozen_pack, inventory, publish, seal, snapshot, verify


def build(folder):
    from pavement_knowledge.thesis_evaluation_v3 import ablation_stats, figures, generalizability_e2e
    from pavement_knowledge.thesis_evaluation_v3.report import write_report

    folder.mkdir()
    config = protocol()
    stats = config["statistics"]
    frame = ablation_stats.evaluate(folder, stats)
    transfer = generalizability_e2e.audit(config["synthetic"])
    write_json(folder/"generalizability_master_audit.json", transfer)
    graphics = figures.render(frame, folder/"figures", stats)
    write_json(folder/"figure_audit.json", graphics)
    forms = frozen_pack()["checks"]
    write_report(folder, frame, transfer, graphics, forms, stats)


def rebuild(stage=None):
    state = snapshot()
    with TemporaryDirectory(prefix="road_e_verify_", dir="/private/tmp") as temp:
        base = Path(temp)
        folders = [base/"first", base/"second"]
        for folder in folders:
            print(f"Phase E / independent build {folder.name}", flush=True)
            env = os.environ | dict(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="42", PYTHONPATH=".:src",
                MPLCONFIGDIR="/private/tmp/roadkg-mpl", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                NUMEXPR_NUM_THREADS="1", OMP_NUM_THREADS="1", VECLIB_MAXIMUM_THREADS="1")
            # Separate processes also reset cached estimators, font state and solver state.
            worker = ("from pathlib import Path\nimport sys\n"
                      "from scripts.thesis_evaluation_v3.run_thesis_evaluation_v3 import build\n"
                      "build(Path(sys.argv[1]))")
            with (base/"solver.log").open("wb") as log:
                subprocess.run([sys.executable, "-B", "-W", "error::FutureWarning", "-c", worker, folder],
                               cwd=ROOT, env=env, check=True, stdout=log)
            if snapshot() != state:
                raise RuntimeError("A protected dependency changed during the build")
        for folder, other in zip(folders, reversed(folders), strict=True):
            seal(folder, state, inventory(other))
        if sha256(folders[0]/"manifest.json") != sha256(folders[1]/"manifest.json"):
            raise RuntimeError("Independent manifests are not byte-identical")
        return publish(folders[0], stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true", help="Check published artifacts without rebuilding")
    mode.add_argument("--verify-replay", action="store_true", help="Rebuild in two fresh Python processes (default)")
    parser.add_argument("--out", type=staging_root, help="Stage a new release without changing published files")
    args = parser.parse_args()
    result = verify() if args.verify_only else rebuild(args.out)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
