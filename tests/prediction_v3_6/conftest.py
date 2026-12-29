"""Deterministic synthetic v3.5 panels. No shared database or mutable project."""

import numpy as np
import pandas as pd
import pytest


@pytest.fixture
def panel():
    def make(n=160, cycles=2, routes=1, blocks=8, offset=0):
        i = np.arange(n)
        parts = []
        for t in range(cycles + 1):
            score = 97 - (i % 13) - t * (0.1 + 0.15 * (i % 7))
            parts.append(
                pd.DataFrame(
                    {
                        "segment_id": i + offset,
                        "route_id": ["R" + str(j % routes) for j in i],
                        "evaluation_year": 2020 + t,
                        "segment_length_m": 100.0,
                        "start_stake_m": i * 100.0,
                        "end_stake_m": i * 100.0 + 100.0,
                        "spatial_block_1km_id": ["b" + str(j % blocks) for j in i],
                        "pavement_age": i % 5 + t,
                        "pci_standard": score,
                        "rqi": score + 1,
                        "rdi": score - 1,
                        "sri": score - 2,
                        "pbi": 98.0,
                        "pqi": score,
                        "lane_code": "A",
                        "direction_code": "UP",
                        "patch_block_m2": i % 2,
                    }
                )
            )
        return pd.concat(parts, ignore_index=True)

    return make
