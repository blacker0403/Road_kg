"""Independent Track A forms. Only score_blind_review may decode the coordinator mapping."""
from collections import Counter
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from random import Random
import secrets
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.pagebreak import Break

from pavement_knowledge.core.hashing import sha256 as file_sha256
from pavement_knowledge.core.io import encode
from pavement_knowledge.thesis_evaluation_v3.blind_analysis import agreement, signed_rank
from . import KNOWLEDGE_KIND, ROOT
from .empirical_voi import EmpiricalBayesPssiPrior, EmpiricalPackagePlanner
from .mechanism_screening import BRIDGE_TUNNEL, CORING, FRESH, PRETREAT, MechanismScreening, legacy_facts

PACK = ROOT / "results/research/knowledge_v4_2/blind_pack_v4_2"
REVISED_PACK = PACK.with_name("blind_pack_v4_2_r1")
LEGACY = ROOT / "results/research/thesis_evaluation_v3/blind_pack"
STEM = "track_a_v4_2_holistic_blind"
MASTER, MIRROR = STEM + ".xlsx", STEM + ".csv"
PROTOCOL = "expert_blind_review_protocol_v4_2.md"
KEY = ".coordinator_sealed_key.json"
REGISTRATION = "blind_registration_v4_2.json"
PUBLIC = (MASTER, MIRROR, PROTOCOL)
SEALED = "sealed_until_both_independent_returns"
TAB = "独立评分"
LABELS = ("方案A", "方案B")
SYSTEMS = ("v4.1", "v4.2")
DIMS = ("规范适用性", "证据可靠性", "复核可行性")
HEADER = ("题号", "方案", "共同条件 · 2025 年", "待评结果", "核对条款", *DIMS)
FIELDS = {
    "bridge_load_check_passed": "桥梁荷载验算", "tunnel_clearance_verified": "隧道净空验算",
    "elevation_constrained": "标高限制", "dual_point_coring_completed": "破坏处与邻近完好处取芯对比",
    "base_intact": "基层完整性", "structural_strength_adequate": "结构强度",
    "rut_depth_mm": "实测车辙深度", "untreated_heavy_deformation": "重度变形处治情况",
    "untreated_severe_crack_or_pothole": "重度裂缝或坑槽处治情况",
}
REGIONS = {"POS_L1": "网级初筛通过", "BND_ADVISORY": "建议条件偏离", "POS_PRETREAT": "需要预处理"}
PRE = {"REPAIR_EXISTING_DISTRESS": "先修复既有病害", "PRE_MICRO_RUT_FILL": "车辙预填补"}
MICRO, OVERLAY = "TRT_MICRO_SURFACING", "TRT_HIGH_TOUGHNESS_ULTRA_THIN"

INSTRUCTIONS = """# 独立专家评审 · Track A

| 项目 | 口径 |
|---|---|
| 交付 | 每位专家单独领取空白工作簿副本和本规程。密钥仅由协调员保管。 |
| 对象 | 2025 年高速公路沥青路面，36 个独立单元，每题两个匿名方案。 |
| 评审 | 独立逐行评判，同题使用相同条件。各题 A/B 顺序独立随机。禁止交换意见或推断版本。 |
| 填报 | 仅填浅黄色 F–H 列，每格 1–5 整数，共 216 格。不得改动其他单元格、排序或插删行。 |
| 回收 | 两人分别另存为独立 XLSX，单独交回协调员。CSV 仅供核对。 |
| 规范适用性 | 条款适用范围、必要检查和处治顺序是否恰当。 |
| 证据可靠性 | 观测、缺测及推定是否分明，能否支撑结果。 |
| 复核可行性 | 项目核验或补测安排是否具体、合理并可执行。 |
| 等级 | 1 明显错误，2 重大缺项，3 可用但需补充，4 基本充分，5 充分且可核。 |
| 指标 | PCI 按标准口径。网级初筛、项目核验、施工设计分别对应 L1、L2、L3。 |
| 病害 | 龟裂为实测病害，水损害成因待查。双点取芯应比较层位、基层完整性和结构差异。 |
| 补测 | FWD 为落锤弯沉检测与强度复核。PSSI 历史值按年度截断至 2024，不能证明设计前六个月内已检测。 |
| 情景 | 概率与信息价值均属研究情景。PSSI≥85 用作强度代理。信息价值为硬条件不确定性预期减少量与新增双方案核验概率之和。 |
| 统计 | 两份完整回收表经协调员确认后，按维度计算 72 行加权 κ 与 36 对均分差的双侧精确 Wilcoxon 检验。 |
"""


def _screen_text(d):
    missing = "、".join(FIELDS[f] for f in d.l2_missing)
    pre = "、".join(PRE[k] for k in d.pretreatment_codes) or "未列专项预处理"
    return f"{REGIONS[d.region]} · {pre}\n项目待核：{missing}\n硬条件信念区间 [{d.Bel:.3f}, {d.Pl:.3f}]"


def _voi_text(planner, sid):
    # Same marginal FWD package for both arms, before other packages or route starts.
    policy = planner.unit_priors[sid]
    p0 = planner.policy["default_pass_probability"]
    gain = planner.value(planner.profiles[sid], planner.fields["PKG_FWD"])
    return (f"FWD 单元补测 · 项目强度待核\n研究先验 PSSI≥80 {policy.get('pssi', p0):.1%}，"
            f"强度代理 {policy.get('structural_strength_adequate', p0):.1%}\n"
            f"信息价值 {gain.objective:.3f} · 不确定性降幅 {gain.delta_U_hard:.3f}")


def _design(units, engine, prior, sample_seed, permutation_rng):
    rng = Random(sample_seed)
    groups = {"bridge_dominant": [], "bridge_partial": [], "tunnel": [],
              "alligator": [], "history": [], "no_history": []}
    for u in sorted((u for u in units if u.candidate), key=lambda u: u.segment_id):
        if sum((u.has_alligator_crack, u.has_bridge_overlap, u.has_tunnel_overlap)) > 1:
            continue  # Mutually exclusive cases isolate the three comparisons.
        if u.has_alligator_crack:
            group = "alligator"
        elif u.has_bridge_overlap:
            group = "bridge_dominant" if u.structure_category == "bridge" else "bridge_partial"
        elif u.has_tunnel_overlap:
            group = "tunnel"
        else:
            group = "history" if u.hist_pssi_value is not None else "no_history"
        groups[group].append(u)
    sample = [(k, u, OVERLAY if k == "tunnel" or i % 2 else MICRO)
              for (k, pool), n in zip(groups.items(), (4, 4, 4, 12, 6, 6), strict=True)
              for i, u in enumerate(rng.sample(pool, n))]
    rng.shuffle(sample)
    selected = [u for _, u, _ in sample]
    before, after = [], []
    for u in selected:
        raw = legacy_facts(u.facts)
        before.append([engine.base.screen(t, raw) for t in engine.base.treatments_for(u.pavement_type)])
        after.append(engine.screen_unit(u))
    planners = (EmpiricalPackagePlanner(selected, before, uniform=True),
                EmpiricalPackagePlanner(selected, after, prior=prior))
    rows, pairs = [], {}
    for i, (kind, u, tid) in enumerate(sample):
        qid = f"Q{i+1:02}"
        indices = "  ".join(f"{k.upper()} {u.facts[k]:.2f}" for k in ("pci", "rqi", "rdi"))
        if kind in ("history", "no_history"):
            case, refs, task = "pssi_voi", [FRESH], "PKG_FWD"
            history = (f"{u.hist_pssi_year} 年 PSSI {u.hist_pssi_value:.2f}"
                       if u.hist_pssi_year is not None else "无同单元历史 PSSI")
            context = f"弯沉补测 · {history}\n{indices}\n本期强度复核未提供"
            outputs = [_voi_text(p, u.segment_id) for p in planners]
        else:
            task = tid
            if kind == "alligator":
                case, refs = "alligator", [CORING, PRETREAT]
                observation = f"龟裂 {u.distress['alligator_crack'].area_m2:g} m² · 水损害待查"
            else:
                case, refs = "bridge_tunnel", [BRIDGE_TUNNEL]
                observation = {"bridge_dominant": "桥梁主覆盖", "bridge_partial": "桥梁部分覆盖",
                               "tunnel": "隧道主覆盖"}[kind]
            if kind != "alligator" and u.facts["has_non_patch_distress"]:
                observation += " · 另有非修补病害"
                refs.append(PRETREAT)
            treatment = "普通微表处" if tid == MICRO else "高韧超薄磨耗层"
            context = f"{observation}\n{indices}\n拟用工法 · {treatment}"
            outputs = [_screen_text(next(d for d in matrix[i] if d.treatment_id == tid))
                       for matrix in (before, after)]
        locator = "\n".join(f"{ref}  #{engine.anchors[ref]['source_locator'].split('#')[1]}" for ref in refs)
        order = permutation_rng.sample(range(2), 2)
        pairs[qid] = dict(stratum=case, subgroup=kind, segment_id=u.segment_id, task=task,
                          source_record_id=u.source_record_id, detail_id=u.detail_id,
                          hist_pssi_source_record_id=u.hist_pssi_source_record_id,
                          structure_source_record_ids=u.structure_source_record_ids,
                          mapping={label: SYSTEMS[j] for label, j in zip(LABELS, order)})
        rows.extend((qid, label, context, outputs[j], locator) for label, j in zip(LABELS, order))
    if len({r["segment_id"] for r in pairs.values()}) != len(pairs):
        raise ValueError("Repeated unit in the paired review")
    return rows, pairs


def _workbook(rows):
    book = Workbook()
    ws = book.active
    ws.title = TAB
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 85
    ws.freeze_panes = "C2"
    ws.append(HEADER)
    for row in rows:
        ws.append([*row, *([None] * len(DIMS))])
    for j, width in enumerate((9, 10, 42, 54, 27, 14, 14, 14), 1):
        ws.column_dimensions[get_column_letter(j)].width = width
    for i, cells in enumerate(ws.rows, 1):
        ws.row_dimensions[i].height = 34 if i == 1 else 92
        for cell in cells:
            j = cell.column
            editable = i > 1 and j > 5
            color = ("0E354F" if i == 1 else "FFF1C4" if editable else
                     "E8F2F4" if (i - 2) // 2 % 2 == 0 else "F8FAFC")
            cell.fill = PatternFill("solid", fgColor=color)
            cell.font = Font(name="PingFang SC", size=11 if j != 5 else 10, bold=i == 1 or j <= 2,
                             color="FFFFFF" if i == 1 else "173C4B")
            cell.alignment = Alignment(horizontal="center" if i == 1 or j <= 2 or editable else "left",
                                       vertical="center", wrap_text=True)
            cell.protection = Protection(locked=not editable)
    ws.protection.sheet = True
    validation = DataValidation(type="whole", operator="between", formula1="1", formula2="5",
                                allow_blank=True, showErrorMessage=True, error="请输入 1–5 的整数。")
    ws.add_data_validation(validation)
    validation.add(f"F2:H{ws.max_row}")
    ws.print_title_rows = "1:1"
    ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    for i in range(7, ws.max_row, 6):
        ws.row_breaks.append(Break(id=i))
    source, target = BytesIO(), BytesIO()
    book.save(source)
    # Fixed ZIP timestamps and no mutable Office creation metadata.
    with ZipFile(source) as src, ZipFile(target, "w") as dst:
        for name in sorted(src.namelist()):
            data = src.read(name)
            if name == "docProps/core.xml":
                from xml.etree import ElementTree as ET
                doc = ET.fromstring(data)
                for child in list(doc):
                    if child.tag.endswith(("}created", "}modified")):
                        doc.remove(child)
                data = ET.tostring(doc, encoding="utf-8")
            dst.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return target.getvalue()


def _safe_path(path):
    path = Path(path)
    if path.absolute().is_relative_to(LEGACY) or path.resolve().is_relative_to(LEGACY):
        raise ValueError("Legacy review material is outside this protocol")
    return path.resolve()


def active_pack():
    """Leave a pre-R1 seed-derived kit in place. Publish a separate registered kit beside it."""
    if PACK.is_symlink() or REVISED_PACK.is_symlink():
        raise ValueError("Blind pack directories cannot be symlinks")
    release = PACK.parent / "manifest.json"
    if release.is_file():
        pins = json.loads(release.read_text(encoding="utf-8"))["outputs_sha256"]
        for folder in (REVISED_PACK, PACK):
            if f"{folder.name}/{REGISTRATION}" in pins:
                if not (folder / REGISTRATION).is_file():
                    raise ValueError("Missing registered blind pack. No key regenerated.")
                return folder
    if REVISED_PACK.exists() or ((PACK / MASTER).exists() and not (PACK / REGISTRATION).exists()):
        return REVISED_PACK
    return PACK


def _registration(pack):
    path = pack / REGISTRATION
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Unregistered blind pack. No files overwritten.")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if (receipt["status"] != SEALED or receipt["pairs"] != 36 or receipt["rows"] != 72
            or any((pack / name).is_symlink() or not (pack / name).is_file()
                   or file_sha256(pack / name) != receipt["public_sha256"][name] for name in PUBLIC)):
        raise ValueError("Registered public master or protocol differs")
    # A released kit has a second, external pin in the run manifest.
    release = pack.parent / "manifest.json"
    if pack in (PACK, REVISED_PACK) and release.is_file():
        pins = json.loads(release.read_text(encoding="utf-8"))["outputs_sha256"]
        name = f"{pack.name}/{REGISTRATION}"
        if name in pins and (file_sha256(path) != pins[name]
                             or receipt["sealed_key_sha256"] != pins[f"{pack.name}/{KEY}"]):
            raise ValueError("Blind registration differs from the release manifest")
    return receipt


def _key_path(out):
    key = out / KEY
    if (key.is_symlink() or not key.is_file() or key.stat().st_nlink != 1
            or key.stat().st_mode & 0o077):
        raise ValueError("A private local coordinator key is required")
    return key


def _publish(out, rows, pairs, sample_seed):
    mirror = StringIO(newline="")
    writer = csv.writer(mirror, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows((*row, *([None] * len(DIMS))) for row in rows)
    public = {MASTER: _workbook(rows), MIRROR: mirror.getvalue().encode("utf-8-sig"),
              PROTOCOL: INSTRUCTIONS.encode()}
    vault = dict(status=SEALED, sample_seed=sample_seed, identity_sha256=sha256(encode(rows).encode()).hexdigest(),
                 knowledge_kind=KNOWLEDGE_KIND, pairs=pairs)
    sealed = (encode(vault) + "\n").encode("utf-8")
    out.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(out / KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(sealed)
    for name, data in public.items():
        with (out / name).open("xb") as stream:
            stream.write(data)
    evidence, scores = _read(out / MASTER, blank=True)
    key_hash = file_sha256(_key_path(out))
    if evidence != rows or key_hash != sha256(sealed).hexdigest():
        raise ValueError("Published evidence or coordinator key differs from the design")
    receipt = dict(status=SEALED, sample_seed=sample_seed, seed=sample_seed, pairs=len(pairs), rows=len(rows),
                   sealed_key_sha256=key_hash, public_sha256={k: sha256(v).hexdigest() for k, v in public.items()},
                   strata=dict(Counter(r["stratum"] for r in pairs.values())),
                   subgroups=dict(Counter(r["subgroup"] for r in pairs.values())),
                   score_cells=len(rows) * len(DIMS),
                   blank_score_cells=sum(v is None for values in scores.values() for v in values))
    with (out / REGISTRATION).open("x", encoding="utf-8") as stream:
        stream.write(encode(receipt) + "\n")
    return receipt


def generate_blind_pack(units, out=None, *, engine=None, prior=None, sample_seed=42, permutation_rng=None):
    out = _safe_path(active_pack() if out is None else out)
    if permutation_rng is not None and out.is_relative_to(ROOT):
        raise ValueError("Test permutation injection is restricted to temporary packs outside the project")
    if any((out / name).exists() or (out / name).is_symlink() for name in (*PUBLIC, KEY, REGISTRATION)):
        receipt = _registration(out)
        _read(out / MASTER, blank=True)
        if receipt["sample_seed"] != sample_seed or file_sha256(_key_path(out)) != receipt["sealed_key_sha256"]:
            raise ValueError("Sample seed or sealed key SHA-256 differs from registration")
        return receipt
    order_rng = secrets.SystemRandom() if permutation_rng is None else permutation_rng
    rows, pairs = _design(units, engine or MechanismScreening(), prior or EmpiricalBayesPssiPrior().fit(),
                          sample_seed, order_rng)
    return _publish(out, rows, pairs, sample_seed)


def _read(path, *, blank=False):
    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        if book.sheetnames != [TAB]:
            raise ValueError("Unexpected workbook tabs")
        header, *body = book[TAB].values
    finally:
        book.close()
    if header != HEADER or len(body) != 72 or any(len(row) != len(HEADER) for row in body):
        raise ValueError("Expected exactly 36 anonymous pairs and the original columns")
    rows, ratings = [], {}
    for i, row in enumerate(body):
        identity, values = row[:5], row[5:]
        expected = (f"Q{i//2+1:02}", LABELS[i % 2])
        if identity[:2] != expected:
            raise ValueError("Missing or altered anonymous pair")
        if blank:
            if any(v is not None for v in values):
                raise ValueError("Master contains ratings")
        elif any(type(v) is not int or not 1 <= v <= 5 for v in values):
            raise ValueError("Complete integer ratings from 1 to 5 are required before key access")
        rows.append(identity)
        ratings[expected] = values
    return rows, ratings


def score_blind_review(first, second, *, pack=None, confirmed=False, sealed_key_sha256=None):
    """Post-return only. Require unchanged public evidence and both complete files before key access."""
    if confirmed is not True:
        raise ValueError("Explicit --confirmed required after two independent returns")
    a, b = _safe_path(first), _safe_path(second)
    pack = _safe_path(active_pack() if pack is None else pack)
    if any(p.is_relative_to(directory) for p in (a, b) for directory in (PACK, REVISED_PACK, pack)):
        raise ValueError("Master paths cannot serve as expert returns")
    if a.samefile(b) or any(p.stat().st_nlink != 1 or p.samefile(pack / MASTER) for p in (a, b)):
        raise ValueError("Two distinct non-master returns are required")
    receipt = _registration(pack)
    original, _ = _read(pack / MASTER, blank=True)
    left, x = _read(a)
    right, y = _read(b)
    if left != original or right != original:
        raise ValueError("Evidence, order or anonymous IDs differ from the blank master")
    registered = receipt["sealed_key_sha256"]
    if sealed_key_sha256 is not None and sealed_key_sha256 != registered:
        raise ValueError("Coordinator SHA-256 differs from registration")
    # Hash and decode the very same bytes. No mapping is parsed before the digest check.
    sealed = _key_path(pack).read_bytes()
    if sha256(sealed).hexdigest() != registered:
        raise ValueError("Sealed key SHA-256 differs from registration")
    vault = json.loads(sealed)
    pairs = vault["pairs"]
    if (vault["status"] != SEALED or vault["sample_seed"] != receipt["sample_seed"]
            or vault["identity_sha256"] != sha256(encode(original).encode()).hexdigest()
            or set(pairs) != {q for q, _ in x} or any(set(p["mapping"]) != set(LABELS)
                or set(p["mapping"].values()) != set(SYSTEMS) for p in pairs.values())):
        raise ValueError("Invalid sealed review design")
    results = {}
    for j, dim in enumerate(DIMS):
        differences = []
        for qid, pair in pairs.items():
            means = {system: (x[qid, label][j] + y[qid, label][j]) / 2 for label, system in pair["mapping"].items()}
            differences.append(means[SYSTEMS[1]] - means[SYSTEMS[0]])
        results[dim] = dict(agreement=agreement([v[j] for v in x.values()], [v[j] for v in y.values()]),
                            paired=signed_rank(differences))
    return dict(pairs=len(pairs), sealed_key_sha256=registered, contrast="v4.2 - v4.1", dimensions=results)
