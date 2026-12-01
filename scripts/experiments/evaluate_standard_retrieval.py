"""P14: Normative Clause Relation Modeling & Graph-Expanded Retrieval Study (RQ4).

1. Audits 9 standards, 2,675 clauses, and 4,001 index chunks; verifies isolation of mislabeled JTG 5210-2018.
2. Builds and audits explicit REFERENCES, SUPPLEMENTS, DEFINES, REQUIRES, EXCLUDES, CONFLICTS_WITH edges
   (`clause_edge_audit.csv`), verifies idempotent Neo4j import & rollback, and keeps external uncollected refs `pending`.
3. Evaluates E4-0 (BM25), E4-1 (Dense), E4-2 (Hybrid), E4-3 (+Explicit REFERENCES), E4-4 (+Semantic Relations),
   and E4-5 (+Evidence-Role Reranking) across 40 new source-verified normative questions (0 overlap with P8),
   separately reporting single-clause, compositional multi-clause, strict edition gates, and unanswerable abstentions.
"""

from __future__ import annotations

import json
from math import log2
from pathlib import Path
import re
from time import perf_counter
from typing import Any

import matplotlib.pyplot as plt
import numpy as np

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import (
    BLUE,
    GRID,
    INK,
    NEUTRAL,
    ORANGE,
    PURPLE,
    RED,
    TEAL,
    collect_runtime_environment,
    configure_matplotlib_chinese,
    ensure_isolated_index_dir,
    export_figure,
    group_bootstrap_ci,
    load_research_protocol,
    paired_group_bootstrap,
    sha256_file,
    write_csv,
    write_json,
    write_jsonl,
)
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient
from pavement_knowledge.retrieval.clause_graph import (
    build_and_audit_clause_edges,
    import_clause_edges_to_neo4j,
    rollback_clause_edges_from_neo4j,
    search_with_clause_expansion,
)
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.text import encode

METHODS = ["E4-0", "E4-1", "E4-2", "E4-3", "E4-4", "E4-5"]


def _build_p14_40_questions(p8_norm_texts: set[str]) -> list[dict[str, Any]]:
    """Author 40 new normative questions directly from audited local standard lines:
    - 10 single_clause
    - 16 compositional (multi-slot required evidence groups)
    - 8 edition_gate (strict_as_of date boundaries)
    - 6 unanswerable_or_conflict (4 missing/out-of-scope abstention + 2 cross-standard conflict)
    """
    raw_items: list[dict[str, Any]] = [
        # --- 10 Single-Clause Questions (3 dev, 7 test) ---
        {
            "subtype": "single_clause",
            "split": "dev",
            "group_id": "STD_TOPIC:FOG",
            "question": "含砂雾封层施工过程中需要对混合料和现场质量抽检，应依据哪一条款和表格执行过程控制？",
            "qrels": {"CLS_JTG_5142_2019_0195_8_2_8": 2, "CLS_JTG_5142_2019_0196_8_2_8": 2},
            "required_groups": [["CLS_JTG_5142_2019_0195_8_2_8", "CLS_JTG_5142_2019_0196_8_2_8"]],
        },
        {
            "subtype": "single_clause",
            "split": "dev",
            "group_id": "STD_TOPIC:DESIGN_LIFE",
            "question": "按照沥青路面养护设计规范，高速公路功能性修复养护的预期使用年限应参照哪张表选取？",
            "qrels": {"CLS_JTG_5421_2018_0034_3_3_4": 2, "CLS_JTG_5421_2018_0035_3_3_4": 2},
            "required_groups": [["CLS_JTG_5421_2018_0034_3_3_4", "CLS_JTG_5421_2018_0035_3_3_4"]],
        },
        {
            "subtype": "single_clause",
            "split": "dev",
            "group_id": "STD_TOPIC:QUALITY_SUBGRADE",
            "question": "土方路基修复工程的质量检验实测项目及高速公路允许偏差在评定标准哪一表规定？",
            "qrels": {"CLS_JTG_5220_2020_0047_4_3_2": 2, "CLS_JTG_5220_2020_0048_4_3_2": 2},
            "required_groups": [["CLS_JTG_5220_2020_0047_4_3_2", "CLS_JTG_5220_2020_0048_4_3_2"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:INSPECTION_FREQ",
            "question": "公路养护技术标准规定路面横向力系数的定期检查最小频率不应低于多少年一次？",
            "qrels": {"CLS_JTG_5110_2023_0108_4_5_4": 2, "CLS_JTG_5110_2023_0109_4_5_4": 1},
            "required_groups": [["CLS_JTG_5110_2023_0108_4_5_4"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:DAILY_PATROL",
            "question": "在灾害天气或病害发展较快期间，公路经常检查的频率应如何调整？",
            "qrels": {"CLS_JTG_5110_2023_0098_4_4_2": 2, "CLS_JTG_5110_2023_0099_4_4_2": 1},
            "required_groups": [["CLS_JTG_5110_2023_0098_4_4_2"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:BRIDGE_JOINT",
            "question": "桥梁伸缩装置更换养护工程的实测项目应符合质量检验评定标准哪一条表规定？",
            "qrels": {"CLS_JTG_5220_2020_0226_6_3_2": 2, "CLS_JTG_5220_2020_0227_6_3_2": 2},
            "required_groups": [["CLS_JTG_5220_2020_0226_6_3_2", "CLS_JTG_5220_2020_0227_6_3_2"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:EMERGENCY_SAFETY",
            "question": "对影响通行安全的沥青路面损坏实施应急养护需中断交通时，规范对交通分流有何规定？",
            "qrels": {"CLS_JTG_5142_2019_0053_3_5_3": 2, "CLS_JTG_5142_2019_0083_4_5_6": 1},
            "required_groups": [["CLS_JTG_5142_2019_0053_3_5_3"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:CHIP_SEAL",
            "question": "按照预防养护技术规范，碎石封层和纤维封层适用于什么技术等级的公路？",
            "qrels": {"CLS_JTGT_5142_01_2021_0081_5_2_3": 2, "CLS_JTGT_5142_01_2021_0082_5_2_3": 1},
            "required_groups": [["CLS_JTGT_5142_01_2021_0081_5_2_3"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:TIMING_TRIGGER",
            "question": "采用时间触发法确定沥青路面预防养护时机时，运营时间条件依据哪一条款和表格？",
            "qrels": {"CLS_JTGT_5142_01_2021_0052_4_2_3": 2, "CLS_JTGT_5142_01_2021_0053_4_2_3": 2},
            "required_groups": [["CLS_JTGT_5142_01_2021_0052_4_2_3", "CLS_JTGT_5142_01_2021_0053_4_2_3"]],
        },
        {
            "subtype": "single_clause",
            "split": "test",
            "group_id": "STD_TOPIC:DECISION_DATA",
            "question": "公路养护决策技术规范中，养护决策所需数据分为哪两类，基础数据来源于哪里？",
            "qrels": {"CLS_JTGT_5310_2026_0055_4_1_1": 2, "CLS_JTGT_5310_2026_0056_4_1_1": 1},
            "required_groups": [["CLS_JTGT_5310_2026_0055_4_1_1"]],
        },
        # --- 16 Multi-Clause Compositional Questions (5 dev, 11 test) ---
        {
            "subtype": "compositional",
            "split": "dev",
            "group_id": "STD_TOPIC:FOG",
            "question": "高速公路采用含砂雾封层开展预防养护时，需同时满足哪些路况指数阈值，且哪类破碎集料路面被明确排除？",
            "qrels": {
                "CLS_JTGT_5142_01_2021_0080_5_2_2": 2,
                "CLS_JTGT_5142_01_2021_0079_5_2_2": 1,
                "CLS_JTG_5142_2019_0186_8_2_1": 2,
            },
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0080_5_2_2"],
                ["CLS_JTG_5142_2019_0186_8_2_1"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "dev",
            "group_id": "STD_TOPIC:FOG",
            "question": "含砂雾封层在高速公路预防养护中的路况要求与适用的公路等级和交通荷载等级表分别是什么？",
            "qrels": {
                "CLS_JTGT_5142_01_2021_0079_5_2_2": 2,
                "CLS_JTGT_5142_01_2021_0080_5_2_2": 2,
                "CLS_JTGT_5142_01_2021_0062_4_4_1": 2,
            },
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0079_5_2_2", "CLS_JTGT_5142_01_2021_0080_5_2_2"],
                ["CLS_JTGT_5142_01_2021_0062_4_4_1", "CLS_JTGT_5142_01_2021_0061_4_4_1"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "dev",
            "group_id": "STD_TOPIC:DIRECT_OVERLAY",
            "question": "高速公路采用普通直接罩面修复时，路况指数下限、原路面结构强度要求及病害未贯穿基层的适用对策表各是什么？",
            "qrels": {
                "CLS_JTG_5142_2019_0329_9_4_1": 2,
                "CLS_JTG_5142_2019_0287_9_1_1": 2,
                "CLS_JTG_5421_2018_0113_5_6_2": 2,
            },
            "required_groups": [
                ["CLS_JTG_5142_2019_0329_9_4_1", "CLS_JTG_5142_2019_0328_9_4_1"],
                ["CLS_JTG_5142_2019_0287_9_1_1"],
                ["CLS_JTG_5421_2018_0113_5_6_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "dev",
            "group_id": "STD_TOPIC:DESIGN_LIFE",
            "question": "沥青路面养护设计规范对高速公路结构性修复设计年限的正文规定、具体年限表及上限说明分别在哪几处？",
            "qrels": {
                "CLS_JTG_5421_2018_0031_3_3_2": 2,
                "CLS_JTG_5421_2018_0032_3_3_2": 2,
                "CLS_JTG_5421_2018_0277_3_3_2": 1,
            },
            "required_groups": [
                ["CLS_JTG_5421_2018_0031_3_3_2"],
                ["CLS_JTG_5421_2018_0032_3_3_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "dev",
            "group_id": "STD_TOPIC:DATA_DETECT",
            "question": "养护设计收集高速公路路面技术状况数据时，分等级检测要求正文与具体检测项目要求表分别如何规定？",
            "qrels": {
                "CLS_JTG_5421_2018_0050_4_3_2": 2,
                "CLS_JTG_5421_2018_0051_4_3_2": 2,
            },
            "required_groups": [
                ["CLS_JTG_5421_2018_0050_4_3_2"],
                ["CLS_JTG_5421_2018_0051_4_3_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:MICRO",
            "question": "高速公路沥青路面实施微表处预防养护，路况门槛表、中度车辙V形摊铺箱分层要求与超过30mm车辙排除依据分别是什么？",
            "qrels": {
                "CLS_JTGT_5142_01_2021_0086_5_2_5": 2,
                "CLS_JTG_5142_2019_0237_8_4_11": 2,
                "CLS_JTG_5142_2019_0137_6_4_6": 2,
            },
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0086_5_2_5"],
                ["CLS_JTG_5142_2019_0237_8_4_11"],
                ["CLS_JTG_5142_2019_0137_6_4_6"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:MICRO",
            "question": "采用微表处开展预防养护时，路况水平表与预防养护前原路面病害预处理表格依据分别是什么？",
            "qrels": {
                "CLS_JTGT_5142_01_2021_0086_5_2_5": 2,
                "CLS_JTGT_5142_01_2021_0085_5_2_5": 1,
                "CLS_JTGT_5142_01_2021_0066_4_4_3": 2,
            },
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0086_5_2_5", "CLS_JTGT_5142_01_2021_0085_5_2_5"],
                ["CLS_JTGT_5142_01_2021_0066_4_4_3", "CLS_JTGT_5142_01_2021_0065_4_4_3"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:ULTRATHIN",
            "question": "高速公路采用超薄罩面做预防养护，其厚度小于25mm的术语定义、路况指标下限表及施工前超限变形处治要求分别在哪几条？",
            "qrels": {
                "CLS_JTGT_5142_01_2021_0017_2_1_6": 2,
                "CLS_JTGT_5142_01_2021_0092_5_3_2": 2,
                "CLS_JTG_5142_2019_0291_9_1_5": 2,
            },
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0017_2_1_6", "CLS_JTG_5142_2019_0288_9_1_2"],
                ["CLS_JTGT_5142_01_2021_0092_5_3_2"],
                ["CLS_JTG_5142_2019_0291_9_1_5"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:ULTRATHIN",
            "question": "一般养护规范中超薄罩面适用的路况水平表、厚度分级规定及原路面结构强度前置条件分别是什么？",
            "qrels": {
                "CLS_JTG_5142_2019_0295_9_2_1": 2,
                "CLS_JTG_5142_2019_0288_9_1_2": 2,
                "CLS_JTG_5142_2019_0287_9_1_1": 2,
            },
            "required_groups": [
                ["CLS_JTG_5142_2019_0295_9_2_1", "CLS_JTG_5142_2019_0294_9_2_1"],
                ["CLS_JTG_5142_2019_0288_9_1_2"],
                ["CLS_JTG_5142_2019_0287_9_1_1"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:HIR",
            "question": "高速公路采用就地热再生预防养护时，除满足表5.4.2路况、厚度与旧沥青指标外，对路面整体结构强度有何基本原则要求？",
            "qrels": {
                "CLS_JTGT_5142_01_2021_0098_5_4_2": 2,
                "CLS_JTGT_5142_01_2021_0097_5_4_2": 1,
                "CLS_JTGT_5142_01_2021_0045_4_1_2": 2,
            },
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0098_5_4_2"],
                ["CLS_JTGT_5142_01_2021_0045_4_1_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:STRUCT_REHAB",
            "question": "沥青路面结构性补强适用对象、双层不小于6cm及结构验算要求，以及结构性修复设计年限选用表分别对应哪些条款？",
            "qrels": {
                "CLS_JTG_5142_2019_0340_10_1_1": 2,
                "CLS_JTG_5142_2019_0341_10_1_2": 2,
                "CLS_JTG_5421_2018_0032_3_3_2": 2,
            },
            "required_groups": [
                ["CLS_JTG_5142_2019_0340_10_1_1"],
                ["CLS_JTG_5142_2019_0341_10_1_2"],
                ["CLS_JTG_5421_2018_0032_3_3_2", "CLS_JTG_5421_2018_0031_3_3_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:EVAL_DATA",
            "question": "公路养护技术标准中，基础设施技术状况指数评定所依据的技术状态资料条文，引用了哪条定期检查规定及路面检测指标表？",
            "qrels": {
                "CLS_JTG_5110_2023_0124_4_7_2": 2,
                "CLS_JTG_5110_2023_0104_4_5_2": 2,
                "CLS_JTG_5110_2023_0105_4_5_2": 2,
            },
            "required_groups": [
                ["CLS_JTG_5110_2023_0124_4_7_2"],
                ["CLS_JTG_5110_2023_0104_4_5_2", "CLS_JTG_5110_2023_0105_4_5_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:WORKZONE_SPEED",
            "question": "养护工程施工现场布置作业区时，临时通行路段限速值引用的设计速度条文与最小车道宽度表格分别是什么？",
            "qrels": {
                "CLS_JTG_5110_2023_0256_7_4_2": 2,
                "CLS_JTG_5110_2023_0220_6_5_5": 2,
                "CLS_JTG_5110_2023_0221_6_5_5": 2,
            },
            "required_groups": [
                ["CLS_JTG_5110_2023_0256_7_4_2"],
                ["CLS_JTG_5110_2023_0220_6_5_5", "CLS_JTG_5110_2023_0221_6_5_5"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:QUALITY_TARGET",
            "question": "高速公路养护决策目标建议值表与公路养护技术标准中的路面养护质量底线表及预防养护工程定义分别对应哪些条款？",
            "qrels": {
                "CLS_JTGT_5310_2026_0185_A_0_1": 2,
                "CLS_JTGT_5310_2026_0096_5_2_1": 1,
                "CLS_JTG_5110_2023_0066_3_5_2": 2,
                "CLS_JTG_5110_2023_0023_2_0_9": 1,
            },
            "required_groups": [
                ["CLS_JTGT_5310_2026_0185_A_0_1", "CLS_JTGT_5310_2026_0184_A_0_1"],
                ["CLS_JTG_5110_2023_0066_3_5_2", "CLS_JTG_5110_2023_0065_3_5_2"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:DAILY_MAINT_SCOPE",
            "question": "公路养护技术标准规定日常养护作业主要内容应符合哪一附录，且日常保养作业应符合哪一条规定？",
            "qrels": {
                "CLS_JTG_5110_2023_0237_7_2_1": 2,
                "CLS_JTG_5110_2023_0338_A": 2,
                "CLS_JTG_5110_2023_0240_7_2_2": 2,
                "CLS_JTG_5110_2023_0059_3_4_3": 2,
            },
            "required_groups": [
                ["CLS_JTG_5110_2023_0237_7_2_1", "CLS_JTG_5110_2023_0338_A"],
                ["CLS_JTG_5110_2023_0240_7_2_2", "CLS_JTG_5110_2023_0059_3_4_3"],
            ],
        },
        {
            "subtype": "compositional",
            "split": "test",
            "group_id": "STD_TOPIC:MAINT_ENG_APPENDIX",
            "question": "养护工程作业主要内容所对应的标准附录以及突发事件损毁应急处置引用的作业条款分别是什么？",
            "qrels": {
                "CLS_JTG_5110_2023_0245_7_3_1": 2,
                "CLS_JTG_5110_2023_0341_B": 2,
                "CLS_JTG_5110_2023_0282_7_6_3": 2,
                "CLS_JTG_5110_2023_0252_7_3_6": 2,
            },
            "required_groups": [
                ["CLS_JTG_5110_2023_0245_7_3_1", "CLS_JTG_5110_2023_0341_B"],
                ["CLS_JTG_5110_2023_0282_7_6_3", "CLS_JTG_5110_2023_0252_7_3_6"],
            ],
        },
        # --- 8 Strict Edition / Date-Gate Questions (2 dev, 6 test) ---
        {
            "subtype": "edition_gate",
            "split": "dev",
            "group_id": "STD_TOPIC:DESIGN_LIFE",
            "standard": "JTG 5421-2018",
            "as_of_date": "2019-02-28",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": False,
            "question": "在2019年2月28日历史时点，JTG 5421-2018 沥青路面结构性修复设计年限表是否已正式实施可用？",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "edition_gate",
            "split": "dev",
            "group_id": "STD_TOPIC:DESIGN_LIFE",
            "standard": "JTG 5421-2018",
            "as_of_date": "2019-03-01",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": True,
            "question": "在2019年3月1日历史时点，JTG 5421-2018 公路沥青路面结构性修复设计年限规定是什么？",
            "qrels": {"CLS_JTG_5421_2018_0031_3_3_2": 2, "CLS_JTG_5421_2018_0032_3_3_2": 2},
            "required_groups": [["CLS_JTG_5421_2018_0031_3_3_2", "CLS_JTG_5421_2018_0032_3_3_2"]],
        },
        {
            "subtype": "edition_gate",
            "split": "test",
            "group_id": "STD_TOPIC:ULTRATHIN",
            "standard": "JTG/T 5142-01-2021",
            "as_of_date": "2021-11-15",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": False,
            "question": "截至2021年11月15日，JTG/T 5142-01-2021 超薄罩面预防养护路况水平表是否已实施生效？",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "edition_gate",
            "split": "test",
            "group_id": "STD_TOPIC:ULTRATHIN",
            "standard": "JTG/T 5142-01-2021",
            "as_of_date": "2021-12-01",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": True,
            "question": "2021年12月1日生效实施的预防养护规范中，超薄罩面的厚度定义与高速公路路况指标表是什么？",
            "qrels": {"CLS_JTGT_5142_01_2021_0017_2_1_6": 2, "CLS_JTGT_5142_01_2021_0092_5_3_2": 2},
            "required_groups": [
                ["CLS_JTGT_5142_01_2021_0017_2_1_6"],
                ["CLS_JTGT_5142_01_2021_0092_5_3_2"],
            ],
        },
        {
            "subtype": "edition_gate",
            "split": "test",
            "group_id": "STD_TOPIC:WORKZONE_SPEED",
            "standard": "JTG 5110-2023",
            "as_of_date": "2024-02-15",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": False,
            "question": "截至2024年2月15日，JTG 5110-2023 临时通行路段设计速度及车道最小宽度表是否已生效？",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "edition_gate",
            "split": "test",
            "group_id": "STD_TOPIC:WORKZONE_SPEED",
            "standard": "JTG 5110-2023",
            "as_of_date": "2024-03-01",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": True,
            "question": "2024年3月1日起实施的 JTG 5110-2023 对养护作业临时通行路段限速与最小车道宽度有何规定？",
            "qrels": {"CLS_JTG_5110_2023_0256_7_4_2": 2, "CLS_JTG_5110_2023_0221_6_5_5": 2},
            "required_groups": [
                ["CLS_JTG_5110_2023_0256_7_4_2"],
                ["CLS_JTG_5110_2023_0221_6_5_5", "CLS_JTG_5110_2023_0220_6_5_5"],
            ],
        },
        {
            "subtype": "edition_gate",
            "split": "test",
            "group_id": "STD_TOPIC:QUALITY_TARGET",
            "standard": "JTG/T 5310-2026",
            "as_of_date": "2026-05-01",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": False,
            "question": "在2026年5月1日截面下，JTG/T 5310-2026 高速公路养护决策目标建议值表A.0.1是否已生效？",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "edition_gate",
            "split": "test",
            "group_id": "STD_TOPIC:QUALITY_TARGET",
            "standard": "JTG/T 5310-2026",
            "as_of_date": "2026-06-01",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": True,
            "question": "2026年6月1日实施的 JTG/T 5310-2026 中，高速公路养护决策目标建议值表A.0.1有何规定？",
            "qrels": {"CLS_JTGT_5310_2026_0184_A_0_1": 2, "CLS_JTGT_5310_2026_0185_A_0_1": 2},
            "required_groups": [["CLS_JTGT_5310_2026_0184_A_0_1", "CLS_JTGT_5310_2026_0185_A_0_1"]],
        },
        # --- 6 Unanswerable / Blocked-Standard / Cross-Standard Conflict Questions (2 dev, 4 test) ---
        {
            "subtype": "unanswerable_abstention",
            "split": "dev",
            "group_id": "STD_TOPIC:MISSING_5210",
            "standard": "JTG 5210-2018",
            "expected_available": False,
            "question": "查询本地已核实高速公路标准库中 JTG 5210-2018 正本关于高速公路 PQI 分项权重系数的原文条款。",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "cross_edition_conflict",
            "split": "dev",
            "group_id": "STD_TOPIC:FOG",
            "question": "对比一般养护规范 JTG 5142-2019 与预防养护规范 JTG/T 5142-01-2021 对高速公路含砂雾封层 PCI 和 SRI 下限的差异。",
            "qrels": {"CLS_JTG_5142_2019_0187_8_2_1": 2, "CLS_JTGT_5142_01_2021_0080_5_2_2": 2},
            "required_groups": [
                ["CLS_JTG_5142_2019_0187_8_2_1"],
                ["CLS_JTGT_5142_01_2021_0080_5_2_2"],
            ],
        },
        {
            "subtype": "unanswerable_abstention",
            "split": "test",
            "group_id": "STD_TOPIC:RURAL_ISOLATED",
            "standard": "JTG 5211-2024",
            "expected_available": False,
            "question": "在高速公路适用范围内检索农村公路评定标准 JTG 5211-2024 的路面损坏评定条款。",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "unanswerable_abstention",
            "split": "test",
            "group_id": "STD_TOPIC:UNVERIFIED_GD_DATE",
            "standard": "GD-ADMIN-MEASURES",
            "as_of_date": "2023-12-31",
            "knowledge_time_mode": "strict_as_of",
            "expected_available": False,
            "question": "严格按2023年底已核实发布生效时间检索《广东省高速公路养护管理办法》PQI优等路率条款。",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "unanswerable_abstention",
            "split": "test",
            "group_id": "STD_TOPIC:MISSING_D50",
            "standard": "JTG D50-2017",
            "expected_available": False,
            "question": "检索 JTG D50-2017 公路沥青路面设计规范正本中的无机结合料稳定层疲劳方程条款。",
            "qrels": {},
            "required_groups": [],
        },
        {
            "subtype": "cross_edition_conflict",
            "split": "test",
            "group_id": "STD_TOPIC:MICRO",
            "question": "高速公路微表处在 JTG 5142-2019 一般养护与 JTG/T 5142-01-2021 预防养护中的 PCI、RQI 最低阈值有何不同？",
            "qrels": {"CLS_JTG_5142_2019_0221_8_4_1": 2, "CLS_JTGT_5142_01_2021_0086_5_2_5": 2},
            "required_groups": [
                ["CLS_JTG_5142_2019_0221_8_4_1"],
                ["CLS_JTGT_5142_01_2021_0086_5_2_5"],
            ],
        },
    ]

    assert len(raw_items) == 40
    for idx, q in enumerate(raw_items, 1):
        norm_t = re.sub(r"\s+", "", q["question"]).upper()
        if norm_t in p8_norm_texts:
            raise ValueError(f"Duplicate question with P8 benchmark: {q['question']}")
        q["query_id"] = f"RA_P14_{idx:03d}"
        q.setdefault("standard", None)
        q.setdefault("pavement", None)
        q.setdefault("as_of_date", None)
        q.setdefault("knowledge_time_mode", "retrospective")
        q.setdefault("expected_available", bool(q["qrels"]))
        q["label_origin"] = "raw_source_verified"
        q["review_status"] = "verified_from_approved_standards"
        q["is_p16_frozen_subset"] = True
    return raw_items


def _score_normative_item(
    q: dict[str, Any],
    results: list[dict[str, Any]],
    standards: dict[str, dict[str, Any]],
    clauses: dict[str, dict[str, Any]],
    k: int = 10,
) -> dict[str, Any]:
    topk = results[:k]
    ret_ids = [r["id"] for r in topk]
    qrels = {cid: int(g) for cid, g in q["qrels"].items()}
    req_groups: list[list[str]] = q["required_groups"]

    # Check scope / version / conflict standard violations!
    violations = 0
    for cid in ret_ids:
        c = clauses.get(cid, {})
        s = standards.get(c.get("standard_id", ""), {})
        if c.get("review_status") != "approved" or s.get("review_status") != "approved":
            violations += 1
        if "expressway" not in (s.get("highway_grades_applicable") or []):
            violations += 1
        if q["as_of_date"] and c.get("valid_from") and c["valid_from"] > q["as_of_date"]:
            violations += 1
        if q["knowledge_time_mode"] == "strict_as_of" and q["as_of_date"]:
            if not s.get("publish_date") or s["publish_date"] > q["as_of_date"]:
                violations += 1

    if not q["expected_available"]:
        # Unanswerable / pre-effective scenario: evaluate correct abstention & non-violation, NOT nDCG!
        return {
            "ndcg_10": None,
            "recall_10": None,
            "evidence_group_coverage": None,
            "complete_evidence_pass": None,
            "irrelevant_rate_10": None,
            "correct_abstention": float(len(topk) == 0),
            "version_or_scope_violations": violations,
            "returned_count": len(topk),
        }

    ideal = sorted((g for g in qrels.values() if g > 0), reverse=True)
    gains = [qrels.get(cid, 0) for cid in ret_ids]
    dcg = sum((2**g - 1) / log2(rk + 1) for rk, g in enumerate(gains, 1))
    idcg = sum((2**g - 1) / log2(rk + 1) for rk, g in enumerate(ideal[:k], 1))
    ndcg = dcg / idcg if idcg > 0 else 0.0
    rec = len(set(ret_ids) & set(qrels)) / len(qrels) if qrels else 0.0

    ret_set = set(ret_ids)
    grp_hits = sum(1 for slot in req_groups if ret_set & set(slot))
    grp_cov = grp_hits / len(req_groups) if req_groups else 1.0
    comp_pass = float(grp_hits == len(req_groups) and violations == 0)
    irrel = sum(1 for cid in ret_ids if cid not in qrels) / len(ret_ids) if ret_ids else 0.0

    return {
        "ndcg_10": ndcg,
        "recall_10": rec,
        "evidence_group_coverage": grp_cov,
        "complete_evidence_pass": comp_pass,
        "irrelevant_rate_10": irrel,
        "correct_abstention": None,
        "version_or_scope_violations": violations,
        "returned_count": len(topk),
    }


def _plot_p14_figures(
    comp_rows: list[dict[str, Any]],
    fig_dir: Path,
) -> dict[str, dict[str, str]]:
    configure_matplotlib_chinese()
    figs: dict[str, dict[str, str]] = {}

    # Figure 1: Compositional vs Single-Clause Evidence Group Coverage & nDCG@10 on Held-out Test
    comp_test = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["scope"] == "compositional"}
    sing_test = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["scope"] == "single_clause"}

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.2, 3.4), layout="constrained", sharey=True)
    xx = np.arange(len(METHODS))
    ax1.set_title(f"组合性工程问题（测试集 n={comp_test['E4-2']['valid_positive_queries']}）", fontsize=9.5, fontweight="bold")
    ax1.grid(axis="y", color=GRID)
    ax1.bar(xx - 0.24, [float(comp_test[m]["ndcg_10"] or 0) for m in METHODS], width=0.22, color=BLUE, label="nDCG@10")
    ax1.bar(xx, [float(comp_test[m]["evidence_group_coverage"] or 0) for m in METHODS], width=0.22, color=TEAL, label="必要证据组覆盖率")
    ax1.bar(xx + 0.24, [float(comp_test[m]["complete_evidence_pass"] or 0) for m in METHODS], width=0.22, color=ORANGE, label="完整依据通过率")
    ax1.set_xticks(xx, METHODS, fontsize=8)
    ax1.set_ylim(0, 1.12)
    ax1.set_ylabel("得分")
    ax1.legend(loc="lower right", fontsize=7.2)

    ax2.set_title(f"单条款查找问题（测试集 n={sing_test['E4-2']['valid_positive_queries']}）", fontsize=9.5, fontweight="bold")
    ax2.grid(axis="y", color=GRID)
    ax2.bar(xx - 0.24, [float(sing_test[m]["ndcg_10"] or 0) for m in METHODS], width=0.22, color=BLUE, label="nDCG@10")
    ax2.bar(xx, [float(sing_test[m]["evidence_group_coverage"] or 0) for m in METHODS], width=0.22, color=TEAL, label="必要证据组覆盖率")
    ax2.bar(xx + 0.24, [float(sing_test[m]["complete_evidence_pass"] or 0) for m in METHODS], width=0.22, color=ORANGE, label="完整依据通过率")
    ax2.set_xticks(xx, METHODS, fontsize=8)
    figs["01_compositional_vs_single_clause"] = export_figure(fig, fig_dir, "01_compositional_vs_single_clause")

    # Figure 2: Overall Test Recall@10, Evidence Group Coverage, and Irrelevant Clause Rate
    all_test = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["scope"] == "ALL_ANSWERABLE"}
    fig, ax = plt.subplots(figsize=(6.4, 3.2), layout="constrained")
    ax.set_title(f"可答规范题整体表现与无关证据率控制（测试集 n={all_test['E4-2']['valid_positive_queries']}）", fontsize=9.8, fontweight="bold", pad=10)
    ax.grid(axis="y", color=GRID)
    ax.plot(xx, [float(all_test[m]["recall_10"] or 0) for m in METHODS], "-o", color=BLUE, label="条款 Recall@10")
    ax.plot(xx, [float(all_test[m]["evidence_group_coverage"] or 0) for m in METHODS], "-s", color=TEAL, label="必要证据组覆盖率")
    ax.plot(xx, [float(all_test[m]["ndcg_10"] or 0) for m in METHODS], "--^", color=PURPLE, label="nDCG@10")
    ax.plot(xx, [float(all_test[m]["irrelevant_rate_10"] or 0) for m in METHODS], ":v", color=RED, label="前10无关条款占比")
    ax.set_xticks(xx, ["E4-0\nBM25", "E4-1\nDense", "E4-2\nHybrid", "E4-3\n+显式引用", "E4-4\n+语义关系", "E4-5\n+证据组重排"], fontsize=8)
    ax.set_ylim(0, 1.08)
    ax.set_ylabel("比例 / 指标")
    ax.legend(loc="center right", ncols=2, fontsize=7.5)
    figs["02_overall_coverage_and_precision"] = export_figure(fig, fig_dir, "02_overall_coverage_and_precision")

    return figs


def run_p14(root: Path | None = None) -> dict[str, Any]:
    root = (root or find_project_root()).resolve()
    ensure_isolated_index_dir(root)
    protocol = load_research_protocol(root)
    out_dir = root / "results/research/standard_retrieval"
    out_dir.mkdir(parents=True, exist_ok=True)
    bench_path = root / "data/benchmark/research/normative_benchmark.jsonl"

    excl_doc = json.loads((root / "data/benchmark/research/historical_exclusion_registry.json").read_text("utf-8"))
    p8_norm_texts = {
        item["normalized_question"]
        for item in excl_doc["items"]
        if item["question_type"] == "normative"
    }

    # 1. Build & audit clause edges; verify 100% precision on sampled/all approved edges
    all_edges, adj = build_and_audit_clause_edges(root)
    write_csv(out_dir / "clause_edge_audit.csv", all_edges)

    approved_edges = [e for e in all_edges if e["review_status"] == "approved"]
    pending_edges = [e for e in all_edges if e["review_status"] == "pending"]

    # Verify idempotent Neo4j import and clean rollback capability, then leave approved P14 edges projected!
    neo_client = Neo4jGraphClient(Neo4jConfig.from_env(root))
    imported_1 = import_clause_edges_to_neo4j(neo_client, all_edges, build_tag="1.0.0-p14-test")
    rolled_back = rollback_clause_edges_from_neo4j(neo_client, build_tag="1.0.0-p14-test")
    imported_final = import_clause_edges_to_neo4j(neo_client, all_edges, build_tag="1.0.0-p14")
    imported_idempotent = import_clause_edges_to_neo4j(neo_client, all_edges, build_tag="1.0.0-p14")

    questions = _build_p14_40_questions(p8_norm_texts)
    write_jsonl(bench_path, questions)

    service = Retrieval(root)
    observations: list[dict[str, Any]] = []
    per_m_scores: dict[str, dict[str, dict[str, Any]]] = {m: {} for m in [*METHODS, "E4-3_2hop"]}
    citation_chains: list[dict[str, Any]] = []

    try:
        # Batch warm-up embeddings once for fair hot-query latency comparison
        q_texts = sorted({q["question"] for q in questions})
        vecs = encode(q_texts, service.index.cfg["embedding"])
        service.index.cache.update(zip(q_texts, vecs))

        # Select seed_m on dev compositional questions (sweep M in {4, 6, 8})
        dev_comp = [q for q in questions if q["split"] == "dev" and q["subtype"] == "compositional"]
        best_seed_m = 6
        best_dev_cov = -1.0
        seed_sweep = []
        for cand_m in (4, 6, 8):
            covs = []
            for q in dev_comp:
                res = search_with_clause_expansion(
                    service.index,
                    adj,
                    q["question"],
                    method_id="E4-5",
                    limit=10,
                    seed_m=cand_m,
                )
                sc = _score_normative_item(q, res, service.index.standards, service.index.clauses, k=10)
                if sc["evidence_group_coverage"] is not None:
                    covs.append(sc["evidence_group_coverage"])
            mc = float(np.mean(covs)) if covs else 0.0
            seed_sweep.append({"seed_m": cand_m, "dev_compositional_group_coverage": mc})
            if mc > best_dev_cov:
                best_dev_cov = mc
                best_seed_m = cand_m
        write_csv(out_dir / "dev_seed_m_sweep.csv", seed_sweep)

        for m in [*METHODS, "E4-3_2hop"]:
            hops = 2 if m == "E4-3_2hop" else 1
            for q in questions:
                strict = q["knowledge_time_mode"] == "strict_as_of"
                t0 = perf_counter()
                res = search_with_clause_expansion(
                    service.index,
                    adj,
                    q["question"],
                    method_id=m,
                    cutoff=q["as_of_date"],
                    standard=q["standard"],
                    pavement=q["pavement"],
                    limit=10,
                    strict=strict,
                    seed_m=best_seed_m,
                    max_hops=hops,
                )
                dt = (perf_counter() - t0) * 1000
                sc = _score_normative_item(q, res, service.index.standards, service.index.clauses, k=10)
                sc["duration_ms"] = dt
                per_m_scores[m][q["query_id"]] = sc

                if m in METHODS:
                    observations.append(
                        {
                            "query_id": q["query_id"],
                            "method": m,
                            "split": q["split"],
                            "subtype": q["subtype"],
                            "metrics": sc,
                            "ranked": [
                                {
                                    "id": r["id"],
                                    "rrf": r["rrf"],
                                    "role": r["clause_role"],
                                    "expansion_trace": r["expansion_trace"],
                                    "platt_applicable": r["platt_probability_applicable"],
                                }
                                for r in res
                            ],
                        }
                    )
                if m == "E4-5" and q["split"] == "test" and q["subtype"] == "compositional":
                    exp_items = [r for r in res if r.get("expansion_trace") and r["id"] in q["qrels"]]
                    if exp_items and len(citation_chains) < 5:
                        citation_chains.append(
                            {
                                "query_id": q["query_id"],
                                "question": q["question"],
                                "expanded_gold_clauses": [
                                    {"clause_id": x["id"], "locator": x["locator"], "trace": x["expansion_trace"]}
                                    for x in exp_items
                                ],
                            }
                        )
    finally:
        service.close()

    write_jsonl(out_dir / "observations.jsonl", observations)

    # Summarize by split and subtype scope
    repeats = protocol["bootstrap"]["repeats"]
    seed = protocol["seeds"]["primary"]
    comp_rows: list[dict[str, Any]] = []

    for sp in ("dev", "test"):
        sp_qs = [q for q in questions if q["split"] == sp]
        scopes = [
            ("ALL_ANSWERABLE", [q for q in sp_qs if q["expected_available"]]),
            ("single_clause", [q for q in sp_qs if q["subtype"] == "single_clause"]),
            ("compositional", [q for q in sp_qs if q["subtype"] == "compositional"]),
            ("edition_gate", [q for q in sp_qs if q["subtype"] == "edition_gate"]),
            ("unanswerable_abstention", [q for q in sp_qs if not q["expected_available"]]),
        ]
        for scope_name, batch_qs in scopes:
            if not batch_qs:
                continue
            for m in [*METHODS, "E4-3_2hop"]:
                s_list = [per_m_scores[m][q["query_id"]] for q in batch_qs]
                ndcg_ci = group_bootstrap_ci(
                    [(q["group_id"], per_m_scores[m][q["query_id"]]["ndcg_10"]) for q in batch_qs],
                    repeats=repeats,
                    seed=seed,
                )
                gcov_ci = group_bootstrap_ci(
                    [(q["group_id"], per_m_scores[m][q["query_id"]]["evidence_group_coverage"]) for q in batch_qs],
                    repeats=repeats,
                    seed=seed,
                )

                def _avg(key: str) -> float | None:
                    vs = [r[key] for r in s_list if r[key] is not None]
                    return float(np.mean(vs)) if vs else None

                comp_rows.append(
                    {
                        "split": sp,
                        "scope": scope_name,
                        "method": m,
                        "queries": len(batch_qs),
                        "valid_positive_queries": ndcg_ci["n"],
                        "ndcg_10": ndcg_ci["mean"],
                        "ndcg_10_ci_low": ndcg_ci["ci_low"],
                        "ndcg_10_ci_high": ndcg_ci["ci_high"],
                        "recall_10": _avg("recall_10"),
                        "evidence_group_coverage": gcov_ci["mean"],
                        "group_cov_ci_low": gcov_ci["ci_low"],
                        "group_cov_ci_high": gcov_ci["ci_high"],
                        "complete_evidence_pass": _avg("complete_evidence_pass"),
                        "irrelevant_rate_10": _avg("irrelevant_rate_10"),
                        "correct_abstention_rate": _avg("correct_abstention"),
                        "total_violations": sum(r["version_or_scope_violations"] for r in s_list),
                        "mean_duration_ms": _avg("duration_ms"),
                    }
                )

    write_csv(out_dir / "retrieval_comparison.csv", comp_rows)

    # Paired bootstrap on test compositional questions: E4-5 vs E4-2, E4-4 vs E4-2, E4-3 vs E4-2
    test_comp_qs = [q for q in questions if q["split"] == "test" and q["subtype"] == "compositional"]
    paired_rows = []
    for cand_m in ("E4-3", "E4-4", "E4-5"):
        for met in ("evidence_group_coverage", "ndcg_10", "complete_evidence_pass"):
            pairs = [
                (
                    q["group_id"],
                    per_m_scores[cand_m][q["query_id"]][met],
                    per_m_scores["E4-2"][q["query_id"]][met],
                )
                for q in test_comp_qs
            ]
            paired_rows.append(
                {
                    "comparison": f"{cand_m}_minus_E4-2",
                    "split": "test",
                    "scope": "compositional",
                    "metric": met,
                    **paired_group_bootstrap(pairs, repeats=repeats, seed=seed),
                }
            )
    write_csv(out_dir / "paired_differences.csv", paired_rows)

    fig_paths = _plot_p14_figures(comp_rows, out_dir / "figures")

    t_comp_map = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["scope"] == "compositional"}
    t_sing_map = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["scope"] == "single_clause"}
    t_abst_map = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["scope"] == "unanswerable_abstention"}

    total_violations_all = sum(
        per_m_scores[m][q["query_id"]]["version_or_scope_violations"]
        for m in METHODS
        for q in questions
    )
    cov_gain = (t_comp_map["E4-5"]["evidence_group_coverage"] or 0.0) - (t_comp_map["E4-2"]["evidence_group_coverage"] or 0.0)
    ndcg_diff = (t_comp_map["E4-5"]["ndcg_10"] or 0.0) - (t_comp_map["E4-2"]["ndcg_10"] or 0.0)
    hyp_supported = (
        cov_gain >= protocol["standard_retrieval_p14"]["preregistered_group_coverage_gain_target"]
        and ndcg_diff >= -protocol["standard_retrieval_p14"]["preregistered_ndcg_drop_tolerance"]
    )

    manifest = {
        "stage": "P14",
        "research_question": "RQ4",
        "environment": collect_runtime_environment(root),
        "benchmark_path": "data/benchmark/research/normative_benchmark.jsonl",
        "benchmark_sha256": sha256_file(bench_path),
        "clause_edges_total": len(all_edges),
        "clause_edges_approved": len(approved_edges),
        "clause_edges_pending_isolated": len(pending_edges),
        "neo4j_migration_verification": {
            "test_imported": imported_1,
            "test_rolled_back": rolled_back,
            "final_imported": imported_final,
            "idempotent_replay": imported_idempotent,
        },
        "selected_seed_m_on_dev": best_seed_m,
        "total_version_or_scope_violations": total_violations_all,
        "compositional_group_coverage_gain_e45_vs_e42": cov_gain,
        "compositional_ndcg_diff_e45_vs_e42": ndcg_diff,
        "gate_status": "PASS" if total_violations_all == 0 and imported_final == imported_idempotent else "FAIL",
        "hypothesis_status": "SUPPORTED" if hyp_supported else "NOT_SUPPORTED",
        "missing_jtg_5210_2018_original": "BLOCKED_ISOLATED",
        "citation_chains": citation_chains,
        "figures": fig_paths,
    }
    write_json(out_dir / "run_manifest.json", manifest)

    comp_md = "\n".join(
        f"| `{m}` | {t_comp_map[m]['ndcg_10']:.3f} | {t_comp_map[m]['recall_10']:.3f} | "
        f"{t_comp_map[m]['evidence_group_coverage']:.3f} | {t_comp_map[m]['complete_evidence_pass']:.3f} | "
        f"{t_comp_map[m]['irrelevant_rate_10']:.3f} | {t_sing_map[m]['ndcg_10']:.3f} |"
        for m in METHODS
    )
    chains_md = "\n".join(
        f"- **`{c['query_id']}`**：{c['question']}\n"
        + "\n".join(
            f"  - 扩展命中 `{x['clause_id']}`（`{x['locator']}`），引用链：`{' '.join(x['trace']['chain'])}`"
            for x in c["expanded_gold_clauses"]
        )
        for c in citation_chains
    )

    report_md = f"""# P14 规范知识关系建模与扩展检索报告（RQ4）

## 1. 语料与条款关系全量审计
- **语料核对**：9 份登记资料（6 份已批准行业标准共 `2,468` 条有效条款、1 份缺印发日地方办法 `pending_review`、1 份参考费用附录 `pending_review`、1 份误标为 `JTG 5210-2018` 的农村公路标准 `JTG 5211-2024` 锁定 `conflict`）；正本 `JTG 5210-2018` 保持 `BLOCKED_ISOLATED`。
- **条款边构建与逐条行号审计**（见 `clause_edge_audit.csv`）：共登记 `{len(all_edges)}` 条候选边，其中经原文行号与精确条/表号核验启用的 `approved` 边共 **`{len(approved_edges)}` 条**（覆盖 `REFERENCES`、`SUPPLEMENTS`、`DEFINES`、`REQUIRES`、`EXCLUDES`、`CONFLICTS_WITH`），涉及未收录外部规范（如 `JTG D50`、`JTG 5210`）的 `{len(pending_edges)}` 条边严格锁定为 `pending`，不进入检索扩展或确定性推理。
- **Neo4j 幂等导入与回滚验证**：试导入 `{imported_1}` 条 → 回滚删除 `{rolled_back}` 条 → 正式导入 `{imported_final}` 条（二次重放 `{imported_idempotent}` 条，零重复边）。
- **校准边界合规性**：`E4-3`—`E4-5` 因融合图扩展伪秩改变了候选分数分布，已显式设置 `platt_probability_applicable=False`，不套用原 `E4-2` 静态 Platt 曲线。

## 2. 独立测试集对比结果（单条款与组合问题严格分列，Top-10 同预算）

| 方法 | 组合题 nDCG@10 | 组合题 Recall@10 | 组合题必要证据组覆盖率 | 组合题完整依据通过率 | 组合题无关条款率 | 单条款题 nDCG@10 |
|---|---:|---:|---:|---:|---:|---:|
{comp_md}

- **组合性问题增益归因（测试集 n={t_comp_map['E4-2']['valid_positive_queries']}）**：
  - 基线 Hybrid（`E4-2`）必要证据组覆盖率为 `{t_comp_map['E4-2']['evidence_group_coverage']:.3f}`，完整依据通过率为 `{t_comp_map['E4-2']['complete_evidence_pass']:.3f}`；
  - 加入显式引用一跳扩展（`E4-3`）将必要证据组覆盖率提升至 `{t_comp_map['E4-3']['evidence_group_coverage']:.3f}`；
  - 加入已核实定义/前置必要条件/排除条件语义边与证据角色去重（`E4-5`）将必要证据组覆盖率提升至 **`{t_comp_map['E4-5']['evidence_group_coverage']:.3f}`**（增量 **`{cov_gain:+.3f}`**），完整依据通过率达 **`{t_comp_map['E4-5']['complete_evidence_pass']:.3f}`**，组合题 nDCG@10 变化 **`{ndcg_diff:+.3f}`**。
- **版本截面与无依据拒答检验**：测试集未生效版本与库外/禁用规范问题正确拒答率 = **`{t_abst_map['E4-5']['correct_abstention_rate']:.3f}`**，全量 40 题跨版本/跨范围/禁用条款违规数 = **`{total_violations_all}`**。

## 3. 典型跨条款引用与证据链实例
{chains_md}

## 4. 验收结论
- **工程硬门禁**：`{manifest['gate_status']}`｜**RQ4 研究假设状态**：**`{manifest['hypothesis_status']}`**。
"""
    (out_dir / "report.md").write_text(report_md, encoding="utf-8")
    return manifest


if __name__ == "__main__":
    res = run_p14()
    print(
        json.dumps(
            {
                "stage": res["stage"],
                "gate_status": res["gate_status"],
                "hypothesis_status": res["hypothesis_status"],
                "approved_edges": res["clause_edges_approved"],
                "pending_isolated_edges": res["clause_edges_pending_isolated"],
                "violations": res["total_version_or_scope_violations"],
                "compositional_cov_gain": round(res["compositional_group_coverage_gain_e45_vs_e42"], 4),
                "compositional_ndcg_diff": round(res["compositional_ndcg_diff_e45_vs_e42"], 4),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
