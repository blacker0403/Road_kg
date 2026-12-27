"""Decision v4.1: unified preventive+rehab rolling planning, target inversion & template export."""
from numbers import Integral
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = ROOT / "configs" / "decision_v4_1" / "decision_v4_1.yaml"


def load_config(path: Path | None = None) -> dict:
    return yaml.safe_load((path or CONFIG_PATH).read_text(encoding="utf-8"))


def validate_horizon(value: int) -> int:
    """Validate at each public entry point, including adapters without a request."""
    if isinstance(value, bool) or not isinstance(value, Integral) or not 1 <= value <= 30:
        raise ValueError("规划年限必须是 1 至 30 之间的整数。")
    return int(value)
