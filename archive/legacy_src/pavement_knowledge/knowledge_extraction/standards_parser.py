"""P4.1 Normative standard document registry and hierarchical clause/table/formula parser."""

from __future__ import annotations

import csv
import hashlib
import re
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from typing import Any

import docx


TRANSFORM_VERSION = "0.4.0-p4"

# Controlled indicator mention patterns for linking Clause -> PerformanceIndicator
INDICATOR_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("IND_MQI", re.compile(r"\bMQI\b|公路技术状况指数|农村公路技术状况指数")),
    ("IND_SCI", re.compile(r"\bSCI\b|路基技术状况指数")),
    ("IND_BCI", re.compile(r"\bBCI\b|桥隧构造物技术状况指数")),
    ("IND_TCI", re.compile(r"\bTCI\b|沿线设施技术状况指数")),
    ("IND_PQI", re.compile(r"\bPQI\b|路面技术状况指数|沥青路面技术状况指数")),
    ("IND_PCI_STD", re.compile(r"\bPCI\b|路面损坏状况指数")),
    ("IND_DR_STD", re.compile(r"\bDR\b|路面破损率")),
    ("IND_RQI", re.compile(r"\bRQI\b|路面行驶质量指数|行驶质量指数")),
    ("IND_RDI", re.compile(r"\bRDI\b|路面车辙深度指数|车辙深度指数")),
    ("IND_PBI", re.compile(r"\bPBI\b|路面跳车指数|跳车指数")),
    ("IND_PWI", re.compile(r"\bPWI\b|路面磨耗指数|磨耗指数")),
    ("IND_SRI", re.compile(r"\bSRI\b|路面抗滑性能指数|抗滑性能指数")),
    ("IND_PSSI", re.compile(r"\bPSSI\b|路面结构强度指数")),
]


@dataclass(frozen=True)
class StandardSpec:
    id: str
    relative_path: str
    claimed_code: str
    claimed_title: str
    actual_code: str
    actual_title: str
    standard_level: str
    publish_date: str | None
    effective_date: str | None
    publish_year: int | None
    effective_year: int | None
    supersedes_code: str | None
    superseded_year: int | None
    applicable_scope: str
    highway_grades_applicable: list[str]
    pavement_type: str
    validity_status: str
    review_status: str
    audit_note: str


STANDARD_SPECS: list[StandardSpec] = [
    StandardSpec(
        id="STD_JTG_5110_2023",
        relative_path="data/standard/JTG 5110-2023 公路养护技术标准.md",
        claimed_code="JTG 5110-2023",
        claimed_title="公路养护技术标准",
        actual_code="JTG 5110-2023",
        actual_title="公路养护技术标准",
        standard_level="mandatory_industry_standard",
        publish_date="2023-11-13",
        effective_date="2024-03-01",
        publish_year=2023,
        effective_year=2024,
        supersedes_code="JTG H10-2009",
        superseded_year=None,
        applicable_scope="各等级公路养护检查、评定、决策、设计、作业与质量管理（强制性行业标准）",
        highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
        pavement_type="composite",
        validity_status="effective",
        review_status="approved",
        audit_note="原文封面与前言核实：2023-11-13发布，2024-03-01实施，替代《公路养护技术规范》(JTG H10-2009)。",
    ),
    StandardSpec(
        id="STD_JTG_5142_2019",
        relative_path="data/standard/JTG 5142-2019 公路沥青路面养护技术规范.md",
        claimed_code="JTG 5142-2019",
        claimed_title="公路沥青路面养护技术规范",
        actual_code="JTG 5142-2019",
        actual_title="公路沥青路面养护技术规范",
        standard_level="industry_standard",
        publish_date="2019-05-28",
        effective_date="2019-09-01",
        publish_year=2019,
        effective_year=2019,
        supersedes_code="JTJ 073.2-2001",
        superseded_year=None,
        applicable_scope="各等级公路沥青路面日常养护、病害处治、封层、功能性罩面、结构性补强及桥隧/白加黑铺装养护",
        highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
        pavement_type="asphalt",
        validity_status="effective",
        review_status="approved",
        audit_note="交通运输部公告第32号核实：2019-05-28发布，2019-09-01实施，废止《公路沥青路面养护技术规范》(JTJ 073.2-2001)。",
    ),
    StandardSpec(
        id="STD_JTG_5210_2018",
        relative_path="data/standard/JTG 5210-2018 公路技术状况评定标准.md",
        claimed_code="JTG 5210-2018",
        claimed_title="公路技术状况评定标准",
        actual_code="JTG 5211-2024",
        actual_title="农村公路技术状况评定标准",
        standard_level="industry_standard_scope_mismatch",
        publish_date="2024-05-20",
        effective_date="2024-08-01",
        publish_year=2024,
        effective_year=2024,
        supersedes_code=None,
        superseded_year=None,
        applicable_scope="冲突警告：文件名与YAML头标称JTG 5210-2018，但实际正文为《农村公路技术状况评定标准》(JTG 5211-2024)，仅适用于三级及以下农村公路，不适用于高速公路！",
        highway_grades_applicable=["rural_class_3", "rural_class_4"],
        pavement_type="composite",
        validity_status="conflict_wrong_standard_content",
        review_status="conflict",
        audit_note="重大来源冲突：正文第10-18行及第1.0.2条明确为 JTG 5211-2024《农村公路技术状况评定标准》（适用于三级及以下农村公路，二级及以上应按JTG 5210执行）。真正的 JTG 5210-2018 原文缺失，严禁将该农村公路条款套用于高速公路。",
    ),
    StandardSpec(
        id="STD_JTG_5220_2020",
        relative_path="data/standard/JTG 5220-2020 公路养护工程质量检验评定标准 第一册 土建工程.md",
        claimed_code="JTG 5220-2020",
        claimed_title="公路养护工程质量检验评定标准 第一册 土建工程",
        actual_code="JTG 5220-2020",
        actual_title="公路养护工程质量检验评定标准 第一册 土建工程",
        standard_level="industry_standard",
        publish_date="2020-08-25",
        effective_date="2021-01-01",
        publish_year=2020,
        effective_year=2021,
        supersedes_code=None,
        superseded_year=None,
        applicable_scope="各等级公路养护工程质量检验评定（不适用于公路应急养护工程）",
        highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
        pavement_type="composite",
        validity_status="effective",
        review_status="approved",
        audit_note="原文封面与第1.0.2条核实：2020-08-25发布，2021-01-01实施；含正文及条文说明附件。",
    ),
    StandardSpec(
        id="STD_JTG_5421_2018",
        relative_path="data/standard/JTG 5421-2018 公路沥青路面养护设计规范.md",
        claimed_code="JTG 5421-2018",
        claimed_title="公路沥青路面养护设计规范",
        actual_code="JTG 5421-2018",
        actual_title="公路沥青路面养护设计规范",
        standard_level="industry_standard",
        publish_date="2018-11-19",
        effective_date="2019-03-01",
        publish_year=2018,
        effective_year=2019,
        supersedes_code=None,
        superseded_year=None,
        applicable_scope="各等级公路沥青路面预防养护与修复养护（功能性/结构性）工程设计",
        highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
        pavement_type="asphalt",
        validity_status="effective",
        review_status="approved",
        audit_note="交通运输部公告第81号核实：2018-11-19发布，2019-03-01实施。",
    ),
    StandardSpec(
        id="STD_JTGT_5142_01_2021",
        relative_path="data/standard/JTG_T 5142-01-2021 公路沥青路面预防养护技术规范.md",
        claimed_code="JTG/T 5142-01-2021",
        claimed_title="公路沥青路面预防养护技术规范",
        actual_code="JTG/T 5142-01-2021",
        actual_title="公路沥青路面预防养护技术规范",
        standard_level="recommended_industry_standard",
        publish_date="2021-08-17",
        effective_date="2021-12-01",
        publish_year=2021,
        effective_year=2021,
        supersedes_code=None,
        superseded_year=None,
        applicable_scope="各等级公路沥青路面预防养护决策、设计、施工与质量控制（行业推荐性标准）",
        highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
        pavement_type="asphalt",
        validity_status="effective",
        review_status="approved",
        audit_note="原文封面核实：2021-08-17发布，2021-12-01实施；与JTG 5142-2019存在部分预防养护路况指数阈值差异（已在冲突表登记）。",
    ),
    StandardSpec(
        id="STD_JTGT_5310_2026",
        relative_path="data/standard/JTG_T 5310-2026 公路养护决策技术规范.md",
        claimed_code="JTG/T 5310-2026",
        claimed_title="公路养护决策技术规范",
        actual_code="JTG/T 5310-2026",
        actual_title="公路养护决策技术规范",
        standard_level="recommended_industry_standard",
        publish_date="2026-03-25",
        effective_date="2026-06-01",
        publish_year=2026,
        effective_year=2026,
        supersedes_code=None,
        superseded_year=None,
        applicable_scope="四级及以上各等级公路养护需求分析、养护规划与年度计划决策（2026-06-01实施，2020-2025历史截面as-of查询时尚未生效）",
        highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
        pavement_type="composite",
        validity_status="effective_from_2026_06_01",
        review_status="approved",
        audit_note="原文封面核实：2026-03-25发布，2026-06-01实施；对2020-2025历史工程回测执行严格生效时间过滤。",
    ),
    StandardSpec(
        id="STD_GD_EXPRESSWAY_ADMIN",
        relative_path="data/standard/广东省高速公路养护管理办法.md",
        claimed_code="GD-ADMIN-MEASURES",
        claimed_title="广东省高速公路养护管理办法",
        actual_code="GD-ADMIN-MEASURES",
        actual_title="广东省高速公路养护管理办法",
        standard_level="provincial_administrative_measure",
        publish_date=None,
        effective_date=None,
        publish_year=None,
        effective_year=None,
        supersedes_code="粤交基〔2015〕1024号",
        superseded_year=None,
        applicable_scope="广东省行政区域内高速公路及收费普通国省道养护和监督管理",
        highway_grades_applicable=["expressway"],
        pavement_type="composite",
        validity_status="unverified_issue_date",
        review_status="pending_review",
        audit_note="原文第四十五条载明'自印发之日起施行，有效期五年，粤交基〔2015〕1024号同时废止'，但当前MD文本未记载具体印发日期与文号，按规范约束标记为unverified_issue_date/pending_review。",
    ),
    StandardSpec(
        id="STD_GD_APPENDIX_A_COST",
        relative_path="data/raw/养护措施费用.docx",
        claimed_code="GD-APPENDIX-A-COST",
        claimed_title="附录A 路面养护对策集（养护措施费用参考资料）",
        actual_code="GD-APPENDIX-A-COST",
        actual_title="附录A 路面养护对策集（养护措施费用参考资料）",
        standard_level="project_reference_appendix",
        publish_date=None,
        effective_date=None,
        publish_year=None,
        effective_year=None,
        supersedes_code=None,
        superseded_year=None,
        applicable_scope="广东省内沥青路面预防与修复养护方案特点、参考价格、一般使用年限与适用情况对比参考（非强制规范）",
        highway_grades_applicable=["expressway"],
        pavement_type="asphalt",
        validity_status="reference_material_unverified",
        review_status="pending_review",
        audit_note="项目参考文档（含表A.1-1~A.1-5、表A.2-1~A.2-3）：无发布年份与价格基准年，UTAC含'55元/m1'待核单位，表A.1-5存在标题与首行交通等级冲突。",
    ),
]


MISSING_REFERENCED_STANDARDS: list[dict[str, str]] = [
    {
        "standard_code": "JTG 5210-2018",
        "title": "公路技术状况评定标准（高速公路及一二级公路正式评定正文）",
        "referenced_by": "JTG 5110-2023 / JTG 5142-2019 / JTG 5421-2018 / 年度评定表",
        "impact": "当前 data/standard/JTG 5210-2018 公路技术状况评定标准.md 实为 JTG 5211-2024《农村公路技术状况评定标准》；高速公路PQI分项权重、PCI/RQI/RDI/SRI精确换算公式及路面病害轻中重定量分界阈值待补充正本核实，本期不编造该部分条款。",
    },
    {
        "standard_code": "JTG/T 5521 / JTG F41-2008",
        "title": "公路沥青路面再生技术规范",
        "referenced_by": "JTG 5142-2019 第6.4.4/14.2.5条、JTG/T 5142-01-2021 第5.1.5条",
        "impact": "就地热再生与冷再生细部配合比及施工参数引用外标，当前仅入库已提供规范中的直接条款。",
    },
    {
        "standard_code": "JTG D50-2017",
        "title": "公路沥青路面设计规范",
        "referenced_by": "JTG 5421-2018 第6.2.2/6.3.1条、JTG 5142-2019 第10.1.8条",
        "impact": "交通荷载等级（轻/中/重/特重/极重累计标准轴载次数区间）及结构力学验算引用该规范，未提供正本前不编造当量轴次数值边界。",
    },
    {
        "standard_code": "JTG F40-2004",
        "title": "公路沥青路面施工技术规范",
        "referenced_by": "JTG 5142-2019 第8/9/10章、JTG 5421-2018 第7.2.4条",
        "impact": "SMA/AC/OGFC常规矿料级配及施工温度控制细节引用该规范。",
    },
    {
        "standard_code": "JTJ 073.1-2001",
        "title": "公路水泥混凝土路面养护技术规范",
        "referenced_by": "JTG 5142-2019 标准一览表、广云高速水泥混凝土路面评定背景",
        "impact": "水泥混凝土路面专项日常与修复养护细则（除 JTG 5220-2020 第5.9-5.13节及 JTG/T 5310-2026 表B-2/B-4外）待补充。",
    },
]


_SUB_SUP_RE = re.compile(r"</?(?:sub|sup)>", re.IGNORECASE)
_SPACED_NUM_RE = re.compile(r"(?<=\d)\s*\.\s*(?=\d)")
_CHINESE_CHAPTER_RE = re.compile(r"^第([一二三四五六七八九十百]+)章\s*(.+)$")
_CHINESE_ARTICLE_RE = re.compile(r"^第([一二三四五六七八九十百]+)条\s*(.*)$")
_APPENDIX_HEADING_RE = re.compile(r"^附录\s*([A-Z])\s*(.*)$")
_SECTION_NUM_RE = re.compile(
    r"^((?:[A-Z]\.\d+|\d+)(?:\.\d+)*)(?:\s+|(?=[一-龥A-Za-z]))(.*)$"
)
_TABLE_CAPTION_RE = re.compile(
    r"^(?:续)?表\s*([A-Z]\s*[-—.]\s*\d+(?:[.\-—]\d+)*|[A-Z]?\s*\d+(?:[.\-—]\d+)*)\s*(.*)$"
)
_NOISE_LINE_RE = re.compile(
    r"^(?:表格行:|表格说明:|图像资源:|!\[\]\(|交通运输部信息公开浏览专用|\|\s*交通运输部信息公开浏览专用\s*\||仲$|存$|浏$)"
)


def _clean_ocr_inline(text: str) -> str:
    s = _SUB_SUP_RE.sub("", text)
    s = s.replace("\uf06c", "•")
    s = _SPACED_NUM_RE.sub(".", s)
    s = re.sub(r"([A-Z])\s*\.\s*(\d)", r"\1.\2", s)
    return re.sub(r"[ \t]+", " ", s).strip()


def _detect_indicators(text: str) -> list[str]:
    found: list[str] = []
    for ind_id, pat in INDICATOR_PATTERNS:
        if pat.search(text):
            found.append(ind_id)
    return found


def _infer_clause_pavement_type(spec: StandardSpec, text: str) -> str:
    has_asphalt = bool(re.search(r"沥青|微表处|雾封层|稀浆封层|碎石封层|超薄|罩面|车辙|泛油|热再生", text))
    has_cement = bool(re.search(r"水泥混凝土|水泥板|断板|换板|刻槽|错台|板底注浆|碎石化|传力杆", text))
    if has_asphalt and has_cement:
        return "composite"
    if has_cement and not has_asphalt:
        return "cement"
    if has_asphalt and not has_cement:
        return "asphalt"
    return spec.pavement_type


def _make_clause_id(std_id: str, seq: int, suffix: str = "") -> str:
    short = std_id.replace("STD_", "")
    if suffix:
        safe = re.sub(r"[^A-Za-z0-9_]", "_", suffix).strip("_")
        return f"CLS_{short}_{seq:04d}_{safe}"[:80]
    return f"CLS_{short}_{seq:04d}"


def _parse_toc_page_map(lines: list[str]) -> dict[str, str]:
    """Extract approximate print page numbers from the standard's Table of Contents if present."""
    toc_pages: dict[str, str] = {}
    in_toc = False
    for raw in lines[:220]:
        cleaned = _clean_ocr_inline(raw.lstrip("#").strip())
        if re.match(r"^目\s*次$", cleaned):
            in_toc = True
            continue
        if in_toc and cleaned.startswith("1 ") and "…" not in raw and "." not in raw[2:]:
            break
        if in_toc:
            for m in re.finditer(r"([A-Z]?\d+(?:\.\d+)*|附录\s*[A-Z])\s*[^0-9.\n…]+?[….\s]+(\d+)", cleaned):
                key = m.group(1).replace(" ", "")
                toc_pages[key] = f"p.{m.group(2)}"
    return toc_pages


def _parse_markdown_standard_clauses(
    spec: StandardSpec,
    source_id: str,
    file_sha256: str,
    lines: list[str],
    *,
    scan_annotations: bool = False,
    guard_formula_boundaries: bool = False,
) -> list[dict[str, Any]]:
    toc_pages = _parse_toc_page_map(lines)
    clauses: list[dict[str, Any]] = []
    seq = 0

    # Skip YAML frontmatter if present
    start_idx = 0
    if lines and lines[0].strip() == "---":
        for idx in range(1, min(len(lines), 25)):
            if lines[idx].strip() == "---":
                start_idx = idx + 1
                break

    # Skip front matter / preface / TOC until Chapter 1 ("1 总则" or "第一章 总则")
    body_start = start_idx
    for idx in range(start_idx, len(lines)):
        raw_s = lines[idx].strip()
        cleaned = _clean_ocr_inline(raw_s.lstrip("#").strip())
        if re.match(r"^(?:##\s*)?1\s*总\s*则$", _clean_ocr_inline(raw_s)) and "…" not in raw_s and ".." not in raw_s:
            body_start = idx
            break
        if _CHINESE_CHAPTER_RE.match(cleaned):
            body_start = idx
            break

    in_back_commentary = False  # JTG 5220-2020 has a full trailing "条文说明" attachment
    inline_commentary_mode = False
    current_chapter_id: str | None = None
    current_section_id: str | None = None
    current_article_id: str | None = None
    current_section_title = ""
    current_chapter_title = ""

    def flush_record(
        clause_number: str,
        clause_type: str,
        parent_id: str | None,
        section_title: str,
        line_start: int,
        line_end: int,
        raw_lines: list[str],
        table_headers: list[str] | None = None,
        table_footnotes: list[str] | None = None,
        parse_warnings: list[str] | None = None,
    ) -> str:
        nonlocal seq
        raw_text = "\n".join(raw_lines).strip()
        if not raw_text:
            return ""
        seq += 1
        cls_id = _make_clause_id(spec.id, seq, clause_number)
        clean_lines = [
            _clean_ocr_inline(ln)
            for ln in raw_lines
            if ln.strip() and not _NOISE_LINE_RE.match(ln.strip())
        ]
        clean_text = "\n".join(clean_lines).strip() or _clean_ocr_inline(raw_text)
        page_hint = toc_pages.get(clause_number.split(".")[0], "")
        if clause_number in toc_pages:
            page_hint = toc_pages[clause_number]
        elif "." in clause_number and ".".join(clause_number.split(".")[:2]) in toc_pages:
            page_hint = toc_pages[".".join(clause_number.split(".")[:2])]
        loc = f"{spec.relative_path}#L{line_start}-L{line_end}"
        if page_hint:
            loc = f"{loc} ({page_hint})"

        record = {
            "id": cls_id,
            "knowledge_kind": "normative_clause",
            "standard_id": spec.id,
            "standard_code": spec.actual_code,
            "claimed_standard_code": spec.claimed_code,
            "clause_number": clause_number,
            "clause_type": clause_type,
            "parent_clause_id": parent_id,
            "prev_clause_id": None,
            "next_clause_id": None,
            "section_title": section_title or spec.actual_title,
            "page_or_location": loc,
            "start_line": line_start,
            "end_line": line_end,
            "raw_text": raw_text,
            "clean_text": clean_text,
            "table_headers": table_headers or [],
            "table_footnotes": table_footnotes or [],
            "referenced_indicators": _detect_indicators(clean_text),
            "pavement_type": _infer_clause_pavement_type(spec, clean_text),
            "applicable_scope": spec.applicable_scope,
            "effective_year": spec.effective_year,
            "valid_from": spec.effective_date,
            "review_status": spec.review_status,
            "source_id": source_id,
            "file_sha256": file_sha256,
            "transform_version": TRANSFORM_VERSION,
        }
        if parse_warnings:
            record["parse_warnings"] = parse_warnings
        clauses.append(record)
        return cls_id

    buf_lines: list[str] = []
    buf_start = body_start + 1
    buf_num = ""
    buf_type = "text_clause"
    buf_parent: str | None = None
    buf_sec_title = ""

    def commit_buffer(end_line_1based: int) -> str:
        nonlocal buf_lines, buf_num
        if not buf_lines or not buf_num:
            buf_lines = []
            buf_num = ""
            return ""
        cid = flush_record(
            clause_number=buf_num,
            clause_type=buf_type,
            parent_id=buf_parent,
            section_title=buf_sec_title,
            line_start=buf_start,
            line_end=max(buf_start, end_line_1based),
            raw_lines=buf_lines,
        )
        buf_lines = []
        buf_num = ""
        return cid

    i = body_start
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        line_no = i + 1
        cleaned_plain = _clean_ocr_inline(stripped.lstrip("#").strip())

        # Stop before publisher book catalog at end of JTG 5142-2019 / JTG 5421-2018
        if re.match(r"^公路工程现行标准[、规范规程指南]*一览表$", cleaned_plain):
            commit_buffer(line_no - 1)
            break

        if scan_annotations and cleaned_plain == "附件":
            marker = next(
                (index for index in range(i + 1, min(i + 10, n)) if lines[index].strip() == "条文说明"),
                None,
            )
            if marker is not None:
                commit_buffer(line_no - 1)
                i = marker + 1
                in_back_commentary = True
                inline_commentary_mode = False
                current_chapter_id = current_section_id = current_article_id = None
                continue

        # Detect JTG 5220-2020 trailing commentary attachment
        if "条文说明" in cleaned_plain and stripped.startswith("#") and ("附件" in cleaned_plain or "JTG" in cleaned_plain):
            commit_buffer(line_no - 1)
            in_back_commentary = True
            inline_commentary_mode = False
            i += 1
            continue

        # Detect inline "## 条文说明" or plain "条文说明"
        if cleaned_plain == "条文说明":
            prev_cid = commit_buffer(line_no - 1)
            if prev_cid:
                current_article_id = prev_cid
            inline_commentary_mode = True
            buf_start = line_no
            base_num = clauses[-1]["clause_number"] if clauses else "0"
            buf_num = f"{base_num}-条文说明"
            buf_type = "commentary"
            buf_parent = current_article_id or current_section_id or current_chapter_id
            buf_sec_title = current_section_title or current_chapter_title
            buf_lines = [line]
            i += 1
            continue

        # Detect Table block (Caption + Markdown pipe table or HTML <table> + notes)
        cap_match = _TABLE_CAPTION_RE.match(cleaned_plain)
        is_table_line = stripped.startswith("|") or "<table" in stripped.lower()
        if (cap_match and not stripped.startswith("#")) or (
            is_table_line and not _NOISE_LINE_RE.match(stripped)
        ):
            prev_cid = commit_buffer(line_no - 1)
            if prev_cid and buf_type == "text_clause":
                current_article_id = prev_cid
            tbl_start = line_no
            tbl_lines: list[str] = [line]
            tbl_num = (
                f"表{cap_match.group(1).replace(' ', '')}"
                if cap_match
                else f"表{(clauses[-1]['clause_number'] if clauses else seq + 1)}"
            )
            tbl_title = cap_match.group(2).strip() if cap_match else ""
            if in_back_commentary:
                tbl_num = f"{tbl_num}(条文说明)"
            i += 1
            seen_grid = is_table_line
            footnotes: list[str] = []
            headers: list[str] = []
            note_pattern = r"^(?:注|附注|[a-d]|\$\^\{?[a-d]\}?\$|<sup>[a-d]</sup>)\s*[:：.\s]?"
            while i < n:
                nxt = lines[i]
                nxt_s = nxt.strip()
                nxt_clean = _clean_ocr_inline(nxt_s)
                if nxt_s.startswith("|") or "<table" in nxt_s.lower():
                    seen_grid = True
                    tbl_lines.append(nxt)
                    if not headers and nxt_s.startswith("|") and "---" not in nxt_s:
                        headers = [_clean_ocr_inline(c) for c in nxt_s.strip("|").split("|") if c.strip()]
                    elif not headers and scan_annotations and "<table" in nxt_s.lower():
                        first_row = re.search(r"<tr\b[^>]*>(.*?)</tr>", nxt_s, flags=re.I)
                        if first_row:
                            cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", first_row[1], flags=re.I)
                            headers = [_clean_ocr_inline(unescape(re.sub(r"<[^>]+>", "", cell))) for cell in cells]
                    elif not headers and "<td" in nxt_s.lower():
                        headers = [
                            _clean_ocr_inline(re.sub(r"<[^>]+>", "", m))
                            for m in re.findall(r"<td[^>]*>(.*?)</td>", nxt_s, flags=re.I)
                        ][:10]
                    i += 1
                    continue
                if nxt_s.startswith("表格说明:") or nxt_s.startswith("表格行:"):
                    tbl_lines.append(nxt)
                    i += 1
                    continue
                if seen_grid and scan_annotations and nxt_s.startswith("<details>"):
                    while i < n:
                        tbl_lines.append(lines[i])
                        i += 1
                        if "</details>" in tbl_lines[-1]:
                            break
                    continue
                if scan_annotations and not seen_grid and re.match(
                    r"^(?:所属政区|主管单位|路线编码|检测时间|调查时间|年月日)", nxt_s
                ):
                    tbl_lines.append(nxt)
                    i += 1
                    continue
                numbered_note = r"^\d+\s*[.．、](?!\d)"
                if seen_grid and (
                    re.match(note_pattern, nxt_s)
                    or (scan_annotations and footnotes and re.match(numbered_note, nxt_s))
                ):
                    tbl_lines.append(nxt)
                    footnotes.append(nxt_clean)
                    i += 1
                    continue
                if not seen_grid and not nxt_s:
                    tbl_lines.append(nxt)
                    i += 1
                    continue
                if seen_grid and not nxt_s:
                    # Peek ahead for footnotes or 续表
                    lookahead = lines[i + 1].strip() if i + 1 < n else ""
                    if re.match(r"^(?:注|附注|<sup>续表|续表|\$\^\{?[a-d]\}?\$)", lookahead) or (
                        scan_annotations and (
                            lookahead.startswith("<details>")
                            or (footnotes and re.match(numbered_note, lookahead))
                        )
                    ):
                        tbl_lines.append(nxt)
                        i += 1
                        continue
                    break
                break
            if seen_grid:
                sec_label = f"{current_section_title} - {tbl_num} {tbl_title}".strip(" -")
                flush_record(
                    clause_number=tbl_num,
                    clause_type="table",
                    parent_id=current_article_id or current_section_id or current_chapter_id,
                    section_title=sec_label,
                    line_start=tbl_start,
                    line_end=i,
                    raw_lines=tbl_lines,
                    table_headers=headers,
                    table_footnotes=footnotes,
                )
            else:
                # Just a stray line starting with 表...
                buf_start = tbl_start
                buf_num = tbl_num
                buf_type = "text_clause"
                buf_parent = current_section_id or current_chapter_id
                buf_sec_title = current_section_title or current_chapter_title
                buf_lines = tbl_lines
            continue

        # Detect Display Formula block $$ ... $$
        if stripped.startswith("$$"):
            prev_cid = commit_buffer(line_no - 1)
            if prev_cid:
                current_article_id = prev_cid
            f_start = line_no
            f_lines = [line]
            i += 1
            formula_warnings: list[str] = []
            if not (len(stripped) > 2 and stripped.endswith("$$")):
                while i < n:
                    cand = lines[i]
                    cand_s = cand.strip()
                    if cand_s.endswith("$$"):
                        f_lines.append(cand)
                        i += 1
                        break
                    if guard_formula_boundaries:
                        cand_plain = _clean_ocr_inline(cand_s.lstrip("#").strip())
                        sec_cand = _SECTION_NUM_RE.match(cand_plain)
                        if (
                            cand_s.startswith(("$$", "#", "<table"))
                            or cand_plain == "条文说明"
                            or bool(_APPENDIX_HEADING_RE.match(cand_plain))
                            or bool(_TABLE_CAPTION_RE.match(cand_plain))
                            or bool(_CHINESE_CHAPTER_RE.match(cand_plain))
                            or bool(_CHINESE_ARTICLE_RE.match(cand_plain))
                            or (
                                sec_cand is not None
                                and sec_cand.group(1).count(".") >= 2
                                and not re.match(r"^[~～\-]", sec_cand.group(2).strip())
                            )
                        ):
                            formula_warnings.append("unclosed_formula_truncated")
                            break
                    f_lines.append(cand)
                    i += 1
            # Capture trailing "公式 ..." and "式中: ..." variable definitions
            scan_explanation = False
            while i < n:
                peek = lines[i].strip()
                following = lines[i + 1].strip() if i + 1 < n else ""
                if scan_annotations:
                    if peek.startswith("$$") or (not peek and following.startswith("$$")):
                        break
                    scan_explanation = scan_explanation or peek.startswith("式中")
                    if scan_explanation:
                        heading = _SECTION_NUM_RE.match(_clean_ocr_inline(peek))
                        if (
                            peek.startswith(("#", "<table", "条文说明"))
                            or _TABLE_CAPTION_RE.match(peek)
                            or (heading and heading[1].count(".") >= 2)
                        ):
                            break
                        f_lines.append(lines[i])
                        i += 1
                        continue
                if not peek or peek.startswith("公式") or peek.startswith("式中") or peek.startswith("$"):
                    if not peek and i + 1 < n and not (
                        lines[i + 1].strip().startswith("公式")
                        or lines[i + 1].strip().startswith("式中")
                        or lines[i + 1].strip().startswith("$")
                    ):
                        break
                    f_lines.append(lines[i])
                    i += 1
                else:
                    break
            joined_f = "\n".join(f_lines)
            tag_m = re.search(r"\\tag\{([^}]+)\}", joined_f)
            tag_code = _clean_ocr_inline(tag_m.group(1)).replace(" ", "") if tag_m else f"式{seq + 1}"
            f_num = f"式({tag_code})" if not tag_code.startswith("式") else tag_code
            if scan_annotations and in_back_commentary:
                f_num += "(条文说明)"
            flush_record(
                clause_number=f_num,
                clause_type="formula",
                parent_id=current_article_id or current_section_id or current_chapter_id,
                section_title=current_section_title or current_chapter_title,
                line_start=f_start,
                line_end=i,
                raw_lines=f_lines,
                parse_warnings=formula_warnings or None,
            )
            continue

        # Detect Chinese Chapter ("第一章 总则")
        ch_cn = _CHINESE_CHAPTER_RE.match(cleaned_plain)
        if ch_cn:
            commit_buffer(line_no - 1)
            inline_commentary_mode = False
            ch_num = f"第{ch_cn.group(1)}章"
            current_chapter_title = f"{ch_num} {ch_cn.group(2).strip()}"
            current_section_title = current_chapter_title
            current_chapter_id = flush_record(
                clause_number=ch_num,
                clause_type="section_header",
                parent_id=None,
                section_title=current_chapter_title,
                line_start=line_no,
                line_end=line_no,
                raw_lines=[line],
            )
            current_section_id = None
            current_article_id = None
            i += 1
            continue

        # Detect Chinese Article ("第一条 ...")
        art_cn = _CHINESE_ARTICLE_RE.match(cleaned_plain)
        if art_cn:
            commit_buffer(line_no - 1)
            inline_commentary_mode = False
            art_num = f"第{art_cn.group(1)}条"
            buf_start = line_no
            buf_num = art_num
            buf_type = "text_clause"
            buf_parent = current_chapter_id
            buf_sec_title = current_section_title or current_chapter_title
            buf_lines = [line]
            current_article_id = None
            i += 1
            continue

        # Detect Appendix heading ("## 附录 A ...")
        app_m = _APPENDIX_HEADING_RE.match(cleaned_plain)
        if app_m and (stripped.startswith("#") or len(cleaned_plain) < 40):
            commit_buffer(line_no - 1)
            inline_commentary_mode = False
            app_code = f"附录{app_m.group(1)}"
            if in_back_commentary:
                app_code = f"{app_code}(条文说明)"
            current_chapter_title = f"{app_code} {app_m.group(2).strip()}".strip()
            current_section_title = current_chapter_title
            current_chapter_id = flush_record(
                clause_number=app_code,
                clause_type="section_header",
                parent_id=None,
                section_title=current_chapter_title,
                line_start=line_no,
                line_end=line_no,
                raw_lines=[line],
            )
            current_section_id = None
            current_article_id = None
            i += 1
            continue

        # Detect "本标准/规范用词用语说明"
        if re.match(r"^本(?:标准|规范)用词用语说明$", cleaned_plain):
            commit_buffer(line_no - 1)
            inline_commentary_mode = False
            buf_start = line_no
            buf_num = "用词用语说明"
            buf_type = "text_clause"
            buf_parent = None
            buf_sec_title = cleaned_plain
            buf_lines = [line]
            i += 1
            continue

        # Detect numbered headings or numbered clauses: e.g. "1 总则", "4.2 预防养护时机", "4.2.1 ...", "A.1.2 ..."
        sec_m = _SECTION_NUM_RE.match(cleaned_plain)
        if sec_m:
            num_code = sec_m.group(1)
            rest_text = sec_m.group(2).strip()
            dots = num_code.count(".")
            # Guard against list items like "1 日常巡查..." inside a clause!
            is_heading = stripped.startswith("#")
            if dots == 0:
                # Top-level chapter ONLY if it's a Markdown heading "## 1 总则" (or "1 总则" <= 20 chars)
                if is_heading and re.match(r"^\d+$", num_code) and int(num_code) <= 20 and len(rest_text) <= 30:
                    commit_buffer(line_no - 1)
                    inline_commentary_mode = False
                    ch_code = f"{num_code}(条文说明)" if in_back_commentary else num_code
                    current_chapter_title = f"{num_code} {rest_text}".strip()
                    current_section_title = current_chapter_title
                    current_chapter_id = flush_record(
                        clause_number=ch_code,
                        clause_type="section_header",
                        parent_id=None,
                        section_title=current_chapter_title,
                        line_start=line_no,
                        line_end=line_no,
                        raw_lines=[line],
                    )
                    current_section_id = None
                    current_article_id = None
                    i += 1
                    continue
            elif dots == 1:
                # e.g. "3.1 一般规定" or "A.1 路面病害人工调查"
                if is_heading or len(rest_text) <= 32:
                    commit_buffer(line_no - 1)
                    inline_commentary_mode = False
                    sec_code = f"{num_code}(条文说明)" if in_back_commentary else num_code
                    current_section_title = f"{num_code} {rest_text}".strip()
                    current_section_id = flush_record(
                        clause_number=sec_code,
                        clause_type="section_header",
                        parent_id=current_chapter_id,
                        section_title=current_section_title,
                        line_start=line_no,
                        line_end=line_no,
                        raw_lines=[line],
                    )
                    current_article_id = None
                    i += 1
                    continue
            elif dots >= 2:
                # Numbered clause e.g. "1.0.1", "4.2.1", "A.1.1", "B.3.1"
                # Note: if currently in inline_commentary_mode and line is e.g. "4.2.2~4.2.3 ...", keep in commentary if '~' follows
                if not re.match(r"^[~～\-]", rest_text):
                    commit_buffer(line_no - 1)
                    if in_back_commentary:
                        cls_code = f"{num_code}(条文说明)"
                        ctype = "commentary"
                    else:
                        inline_commentary_mode = False
                        cls_code = num_code
                        ctype = "text_clause"
                    buf_start = line_no
                    buf_num = cls_code
                    buf_type = ctype
                    buf_parent = current_section_id or current_chapter_id
                    buf_sec_title = current_section_title or current_chapter_title
                    buf_lines = [line]
                    current_article_id = None
                    i += 1
                    continue

        # Otherwise append to current buffer if active
        if scan_annotations and not buf_num and cleaned_plain and current_chapter_id:
            parent = current_article_id or current_section_id or current_chapter_id
            buf_start = line_no
            buf_num = "续文"
            buf_type = "commentary" if in_back_commentary else "continuation"
            buf_parent = parent
            buf_sec_title = current_section_title or current_chapter_title
        if buf_num:
            buf_lines.append(line)
        i += 1

    commit_buffer(n)

    # Wire prev_clause_id / next_clause_id sequentially within this document
    for idx, item in enumerate(clauses):
        if idx > 0:
            item["prev_clause_id"] = clauses[idx - 1]["id"]
        if idx + 1 < len(clauses):
            item["next_clause_id"] = clauses[idx + 1]["id"]

    return clauses


def link_continuation_tables(clauses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Link 续表 clauses to their anchor table and inherit headers if missing."""
    anchors: dict[tuple[str, str], dict[str, Any]] = {}
    for clause in clauses:
        if clause.get("clause_type") != "table":
            continue
        key = (clause["standard_id"], clause["clause_number"])
        is_cont = clause.get("raw_text", "").lstrip().startswith("续表")
        if not is_cont and key not in anchors:
            anchors[key] = clause
            continue
        anchor = anchors.get(key)
        if anchor is not None and anchor["id"] != clause["id"]:
            clause["continuation_of_clause_id"] = anchor["id"]
            if not clause.get("table_headers") and anchor.get("table_headers"):
                clause["table_headers"] = list(anchor["table_headers"])
            anchor.setdefault("continuation_clause_ids", []).append(clause["id"])
    return clauses


def _deduplicate_docx_logical_rows(table: docx.table.Table) -> list[list[str]]:
    """Collapse vertically merged repeated rows in DOCX tables into logical rows while preserving all cell text."""
    logical_rows: list[list[str]] = []
    seen_Restart_tcs: set[int] = set()
    for row in table.rows:
        first_tc_id = id(row.cells[0]._tc)
        if first_tc_id in seen_Restart_tcs and len(table.columns) <= 4:
            # Vertically merged row in Tables 5 & 6 where all 3 columns share identical _tc objects
            if all(id(c._tc) in seen_Restart_tcs for c in row.cells):
                continue
        for c in row.cells:
            seen_Restart_tcs.add(id(c._tc))
        cells_txt: list[str] = []
        for cell in row.cells:
            txt = " / ".join(
                ln.strip().replace("\uf06c", "•")
                for ln in cell.text.splitlines()
                if ln.strip()
            )
            cells_txt.append(txt)
        logical_rows.append(cells_txt)
    return logical_rows


DOCX_TABLE_META: list[tuple[str, str, str, str]] = [
    ("表A.1-1", "A.1 预防养护对策集 - 表A.1-1 预防养护一：热拌密级配混合料及特点对比", "asphalt", "pending_review"),
    ("表A.1-2", "A.1 预防养护对策集 - 表A.1-2 预防养护二：冷拌混合料方案及特点对比", "asphalt", "pending_review"),
    ("表A.1-3", "A.1 预防养护对策集 - 表A.1-3 预防养护三：大孔隙排水混合料方案及特点对比", "asphalt", "pending_review"),
    ("表A.1-4", "A.1 预防养护对策集 - 表A.1-4 各预防性养护方案适用情况（重、特重交通）", "composite", "pending_review"),
    ("表A.1-5", "A.1 预防养护对策集 - 表A.1-5 各预防性养护方案适用情况（中、轻交通）[标题与首行冲突]", "composite", "conflict"),
    ("表A.2-1", "A.2 修复养护对策集 - 表A.2-1 功能性修复工程常用结构组合形式", "asphalt", "pending_review"),
    ("表A.2-2", "A.2 修复养护对策集 - 表A.2-2 结构性修复工程常用结构组合形式", "asphalt", "pending_review"),
    ("表A.2-3", "A.2 修复养护对策集 - 表A.2-3 罩面层GAC、SMA类混合料特点比较", "asphalt", "pending_review"),
]


def _parse_cost_docx_clauses(
    spec: StandardSpec,
    source_id: str,
    file_sha256: str,
    docx_path: Path,
) -> list[dict[str, Any]]:
    doc = docx.Document(str(docx_path))
    clauses: list[dict[str, Any]] = []
    seq = 0

    # Section A.1 & A.2 intro headers
    sec_a1_id = _make_clause_id(spec.id, 1, "A_1")
    sec_a2_id = _make_clause_id(spec.id, 2, "A_2")
    p_texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    a1_intro = "\n".join(p_texts[:3])
    a2_intro = "\n".join(p for p in p_texts if "A.2" in p)

    for sec_id, cnum, title, raw_txt, loc in [
        (sec_a1_id, "A.1", "附录A A.1 预防养护对策集", a1_intro, f"{spec.relative_path}#paragraph=0-2"),
        (sec_a2_id, "A.2", "附录A A.2 修复养护对策集", a2_intro, f"{spec.relative_path}#paragraph=15-16"),
    ]:
        seq += 1
        clauses.append(
            {
                "id": sec_id,
                "knowledge_kind": "normative_clause",
                "standard_id": spec.id,
                "standard_code": spec.actual_code,
                "claimed_standard_code": spec.claimed_code,
                "clause_number": cnum,
                "clause_type": "section_header",
                "parent_clause_id": None,
                "prev_clause_id": None,
                "next_clause_id": None,
                "section_title": title,
                "page_or_location": loc,
                "start_line": 0,
                "end_line": 0,
                "raw_text": raw_txt,
                "clean_text": _clean_ocr_inline(raw_txt),
                "table_headers": [],
                "table_footnotes": [],
                "referenced_indicators": _detect_indicators(raw_txt),
                "pavement_type": "asphalt",
                "applicable_scope": spec.applicable_scope,
                "effective_year": None,
                "valid_from": None,
                "review_status": "pending_review",
                "source_id": source_id,
                "file_sha256": file_sha256,
                "transform_version": TRANSFORM_VERSION,
            }
        )

    for t_idx, table in enumerate(doc.tables):
        tbl_code, sec_title, ptype, rstatus = DOCX_TABLE_META[t_idx]
        logical_rows = _deduplicate_docx_logical_rows(table)
        md_lines = [f"{sec_title}"]
        if logical_rows:
            md_lines.append("| " + " | ".join(logical_rows[0]) + " |")
            md_lines.append("| " + " | ".join(["---"] * len(logical_rows[0])) + " |")
            for r in logical_rows[1:]:
                md_lines.append("| " + " | ".join(r) + " |")
        raw_txt = "\n".join(md_lines)
        footnotes: list[str] = []
        if tbl_code == "表A.1-1":
            footnotes.append("注：UTAC价格栏原文为'2cm的55元/m1左右'，保留原始单位待核。")
        elif tbl_code == "表A.1-2":
            footnotes.append("注：CAP与EST材料厚度行填0.5cm，但优点(3)文字写'厚度薄，仅1cm'，存在内部描述差异。")
        elif tbl_code == "表A.1-5":
            footnotes.append("冲突警告：段落标题为'表A.1-5 各预防性养护方案适用情况（中、轻交通）'，但表内首行交通等级全部写为'重、特重'，禁止启用。")

        seq += 1
        cls_id = f"CLS_GD_APPENDIX_A_{tbl_code.replace('表', '').replace('.', '_').replace('-', '_')}"
        parent_id = sec_a1_id if tbl_code.startswith("表A.1") else sec_a2_id
        clauses.append(
            {
                "id": cls_id,
                "knowledge_kind": "normative_clause",
                "standard_id": spec.id,
                "standard_code": spec.actual_code,
                "claimed_standard_code": spec.claimed_code,
                "clause_number": tbl_code,
                "clause_type": "table",
                "parent_clause_id": parent_id,
                "prev_clause_id": None,
                "next_clause_id": None,
                "section_title": sec_title,
                "page_or_location": f"{spec.relative_path}#table={t_idx}({tbl_code})",
                "start_line": t_idx + 1,
                "end_line": t_idx + 1,
                "raw_text": raw_txt,
                "clean_text": _clean_ocr_inline(raw_txt),
                "table_headers": logical_rows[0] if logical_rows else [],
                "table_footnotes": footnotes,
                "referenced_indicators": _detect_indicators(raw_txt),
                "pavement_type": ptype,
                "applicable_scope": spec.applicable_scope,
                "effective_year": None,
                "valid_from": None,
                "review_status": rstatus,
                "source_id": source_id,
                "file_sha256": file_sha256,
                "transform_version": TRANSFORM_VERSION,
            }
        )

    for idx, item in enumerate(clauses):
        if idx > 0:
            item["prev_clause_id"] = clauses[idx - 1]["id"]
        if idx + 1 < len(clauses):
            item["next_clause_id"] = clauses[idx + 1]["id"]
    return clauses


def link_continuation_tables(clauses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Link 续表 clauses to their anchor table and inherit headers if missing."""
    anchors: dict[tuple[str, str], dict[str, Any]] = {}
    for clause in clauses:
        if clause.get("clause_type") != "table":
            continue
        key = (clause["standard_id"], clause["clause_number"])
        is_cont = clause.get("raw_text", "").lstrip().startswith("续表")
        if not is_cont and key not in anchors:
            anchors[key] = clause
            continue
        anchor = anchors.get(key)
        if anchor is not None and anchor["id"] != clause["id"]:
            clause["continuation_of_clause_id"] = anchor["id"]
            if not clause.get("table_headers") and anchor.get("table_headers"):
                clause["table_headers"] = list(anchor["table_headers"])
            anchor.setdefault("continuation_clause_ids", []).append(clause["id"])
    return clauses


def extract_standards_and_clauses(
    root: Path,
    manifest_csv_path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Verify SHA-256 against source_manifest.csv and extract standards + clauses."""
    with manifest_csv_path.open(encoding="utf-8-sig", newline="") as f:
        manifest = {row["relative_path"]: row for row in csv.DictReader(f)}

    standards: list[dict[str, Any]] = []
    all_clauses: list[dict[str, Any]] = []

    for spec in STANDARD_SPECS:
        file_path = root / spec.relative_path
        if not file_path.exists():
            raise FileNotFoundError(f"Missing standard/reference file: {file_path}")
        raw_bytes = file_path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        src_entry = manifest.get(spec.relative_path)
        if not src_entry:
            raise ValueError(f"{spec.relative_path} not registered in source_manifest.csv")
        if src_entry["sha256"] != sha256:
            raise ValueError(
                f"SHA-256 mismatch for {spec.relative_path}: expected {src_entry['sha256']}, got {sha256}"
            )
        source_id = src_entry["source_id"]

        if spec.relative_path.endswith(".docx"):
            doc_clauses = _parse_cost_docx_clauses(spec, source_id, sha256, file_path)
        else:
            lines = raw_bytes.decode("utf-8").splitlines()
            doc_clauses = _parse_markdown_standard_clauses(spec, source_id, sha256, lines)

        all_clauses.extend(doc_clauses)

        standards.append(
            {
                "id": spec.id,
                "knowledge_kind": "normative_clause",
                "standard_code": spec.actual_code,
                "claimed_standard_code": spec.claimed_code,
                "title": spec.actual_title,
                "claimed_title": spec.claimed_title,
                "standard_level": spec.standard_level,
                "publish_date": spec.publish_date,
                "effective_date": spec.effective_date,
                "publish_year": spec.publish_year,
                "effective_year": spec.effective_year,
                "supersedes_code": spec.supersedes_code,
                "superseded_year": spec.superseded_year,
                "applicable_scope": spec.applicable_scope,
                "highway_grades_applicable": spec.highway_grades_applicable,
                "pavement_type": spec.pavement_type,
                "validity_status": spec.validity_status,
                "review_status": spec.review_status,
                "has_filename_content_conflict": spec.claimed_code != spec.actual_code,
                "clause_count": len(doc_clauses),
                "table_count": sum(1 for c in doc_clauses if c["clause_type"] == "table"),
                "formula_count": sum(1 for c in doc_clauses if c["clause_type"] == "formula"),
                "source_id": source_id,
                "relative_path": spec.relative_path,
                "file_sha256": sha256,
                "valid_from": spec.effective_date,
                "audit_note": spec.audit_note,
                "transform_version": TRANSFORM_VERSION,
            }
        )

    return standards, all_clauses
