"""JTG 5210—2018, §7.4.3 and Table 4.0.2, for expressway asphalt."""

from typing import Literal

import numpy as np

STANDARD_URL = "https://xxgk.mot.gov.cn/jigou/glj/202006/P020230330565298344924.pdf"
PQI_WEIGHTS = {"pci_standard": 0.35, "rqi": 0.30, "rdi": 0.15, "pbi": 0.10, "sri": 0.10}
SUBINDICES = tuple(PQI_WEIGHTS)
Grade = Literal["excellent", "good", "fair", "inferior", "poor"]
GRADES_ASCENDING: tuple[Grade, ...] = ("poor", "inferior", "fair", "good", "excellent")
GRADE_LABELS = {
    "excellent": "优", "good": "良", "fair": "中", "inferior": "次", "poor": "差",
}

# Operational thresholds specified for this experiment.
PREVENTIVE_THRESHOLDS = {"pci_standard": 90.0, "rdi": 85.0, "sri": 80.0, "pqi": 90.0}


def synthesize_pqi(pci_standard, rqi, rdi, pbi, sri):
    """Weighted sum for scalars or aligned arrays, for the SRI choice in §7.4.3."""
    return sum(
        weight * value
        for weight, value in zip(PQI_WEIGHTS.values(), (pci_standard, rqi, rdi, pbi, sri))
    )


def grade_codes(scores, *, expressway_pci: bool = False):
    """Return ordered grades from 0 (poor) to 4 (excellent)."""
    excellent = 92 if expressway_pci else 90
    return np.searchsorted((60, 70, 80, excellent), scores, side="right")


def jtg_grade(score: float, *, expressway_pci: bool = False) -> Grade:
    if not 0 <= score <= 100:
        raise ValueError("A grade requires a finite score in [0, 100]")
    return GRADES_ASCENDING[grade_codes(score, expressway_pci=expressway_pci)]
