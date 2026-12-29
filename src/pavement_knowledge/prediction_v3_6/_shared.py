"""共享的单位标识、指标顺序和权重，均采用 v3.5 的沥青路面口径。"""

import numpy as np

from pavement_knowledge.prediction_v3_5 import panel_builder as ds

from . import CFG

BLOCK = "spatial_block_1km_id"
KEY = ["segment_id", "route_id"]
IDS = KEY + ["segment_length_m", BLOCK]
CORE = ds.CORE
FIVE = CORE + ["pbi"]
NAMES = ds.SHORT
Q = ["q10", "q50", "q90"]
END = [k + "_end" for k in CORE]
W = np.asarray(CFG["weights"], dtype=float)
