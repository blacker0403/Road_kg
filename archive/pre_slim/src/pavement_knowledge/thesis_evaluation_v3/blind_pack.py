"""Prepare immutable blank forms, a separate coordinator key and exact UTF-8 CSV mirrors."""
import csv
from hashlib import sha256 as digest
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from lxml import etree as xml
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v3_1.integrity import write_json
from . import ROOT
from .blind_cases import LABEL, PAIR, track_a, track_b

KEY = "sealed_key_do_not_open_before_rating.json"
BUILDER = ROOT/"scripts/thesis_evaluation_v3/workbook.mjs"
RUNTIME = Path.home()/".cache/codex-runtimes/codex-primary-runtime/dependencies/node"
TAB = "独立评分"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def input_names(cfg, track):
    return [*cfg[track]["dimensions"], cfg["preference"], *cfg["other_inputs"]]


def _sheet(name, rows, ratings=(), validation=None):
    header = list(rows[0])
    if any(list(row) != header for row in rows):
        raise ValueError("Inconsistent table columns")
    return dict(name=name, header=header, rows=[list(r.values()) for r in rows],
                ratings=list(ratings), validation=validation or {})


def _mirror(path, sheet):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        w = csv.writer(stream, lineterminator="\n")
        w.writerow(sheet["header"])
        w.writerows(sheet["rows"])


def _normalize(source, path, sheets):
    # Exporters vary in freeze-pane persistence. Set both axes and filters in schema order.
    stamp = (2000, 1, 1, 0, 0, 0)
    with ZipFile(source) as src, ZipFile(path, "w") as dst:
        # The exporter draws random relationship IDs even for identical cells.
        rels = {}
        for name in ("_rels/.rels", "xl/_rels/workbook.xml.rels"):
            rels[name] = {r.get("Id"): f"rId{i}" for i, r in enumerate(xml.fromstring(src.read(name)), 1)}
        for name in sorted(src.namelist()):
            content = src.read(name)
            if name in rels or name == "xl/workbook.xml":
                doc = xml.fromstring(content)
                attr = "Id" if name in rels else "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
                ids = rels[name if name in rels else "xl/_rels/workbook.xml.rels"]
                for element in doc.iter():
                    if attr in element.attrib:
                        element.set(attr, ids[element.get(attr)])
                content = xml.tostring(doc, encoding="utf-8")
            if name == "docProps/core.xml":
                doc = xml.fromstring(content)
                for field in ("created", "modified"):
                    for tag in doc.iter("{http://purl.org/dc/terms/}"+field):
                        tag.text = "2000-01-01T00:00:00Z"
                content = xml.tostring(doc, encoding="utf-8")
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                table = sheets[int(Path(name).stem.removeprefix("sheet"))-1]
                doc = xml.fromstring(content)
                views = doc.find(NS+"sheetViews")
                if views is None:
                    views = xml.Element(NS+"sheetViews")
                    doc.insert(next(i for i, e in enumerate(doc) if e.tag in
                               (NS+"sheetFormatPr", NS+"cols", NS+"sheetData")), views)
                views.clear()
                view = xml.SubElement(views, NS+"sheetView", workbookViewId="0", showGridLines="0")
                xml.SubElement(view, NS+"pane", xSplit="2", ySplit="1", topLeftCell="C2",
                               activePane="bottomRight", state="frozen")
                xml.SubElement(view, NS+"selection", pane="bottomRight", activeCell="C2", sqref="C2")
                dimension = f"A1:{get_column_letter(len(table['header']))}{len(table['rows'])+1}"
                if doc.find(NS+"autoFilter") is None:
                    doc.find(NS+"sheetData").addnext(xml.Element(NS+"autoFilter", ref=dimension))
                for rule in doc.iter(NS+"dataValidation"):
                    rule.attrib.update(dict(allowBlank="1", showErrorMessage="1", errorStyle="stop",
                                            errorTitle="输入不符", error="请按评审规程填写整数或下拉选项。"))
                content = xml.tostring(doc, encoding="utf-8")
            dst.writestr(ZipInfo(name, stamp), content, compress_type=ZIP_DEFLATED)


def _workbook(path, sheets, preview=None):
    with TemporaryDirectory(prefix="road_e_sheet_", dir="/private/tmp") as tmp:
        work = Path(tmp)
        (work/"node_modules").symlink_to(RUNTIME/"node_modules", target_is_directory=True)
        shutil.copyfile(BUILDER, work/"workbook.mjs")
        xlsx = work/"public.xlsx"
        job = work/"job.json"
        write_json(job, dict(sheets=sheets, path=str(xlsx), preview=str(preview) if preview else None))
        subprocess.run([RUNTIME/"bin/node", work/"workbook.mjs", job], cwd=work, check=True,
                       stdout=subprocess.DEVNULL)
        # Run print-layout setup on the staged frozen panes, then re-seal all ZIP members.
        formatted = work/"formatted.xlsx"
        _normalize(xlsx, formatted, sheets)
        roles = ["--middle", "--print-output", TAB, "--print-output", sheets[1]["name"]]
        for script, args in (("set_default_font", roles), ("check_style", roles), ("check_formulas", [])):
            subprocess.run([sys.executable, "-W", "error::FutureWarning", sheet_tools()/(script+".py"),
                            formatted, *args], check=True, cwd=work, stdout=subprocess.DEVNULL)
        _normalize(formatted, path, sheets)


def sheet_tools():
    root = Path.home()/".codex/plugins/cache/openai-primary-runtime/spreadsheets"
    return max(root.glob("*/skills/spreadsheets/container_tools"), key=lambda p: p.parents[2].name)


def _canon(value):
    if isinstance(value, (float, int)):
        return format(value, ".14g")
    return "" if value is None else str(value)


def identity_hash(tables, inputs):
    """Bind all displayed evidence, pair identities and column names, independent of OOXML metadata."""
    data = []
    for i, (title, rows) in enumerate(tables):
        header = list(rows[0])
        cells = [[_canon(v) for k, v in zip(header, row, strict=True) if i or k not in inputs] for row in rows[1:]]
        data.append([title, header, cells])
    return digest(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def read_tables(path):
    book = load_workbook(BytesIO(Path(path).read_bytes()), read_only=True, data_only=False)
    try:
        return [(sheet.title, list(sheet.values)) for sheet in book]
    finally:
        book.close()


def verify_blank(folder, cfg):
    """Examine all human cells in both media. Does not access any sealed mapping."""
    result = {}
    for track in ("track_a", "track_b"):
        spec = cfg[track]
        path = folder/(spec["stem"]+".xlsx")
        tables = read_tables(path)
        names = input_names(cfg, track)
        header, *rows = tables[0][1]
        indices = [header.index(k) for k in names]
        if (tables[0][0] != TAB or len(tables) != 2 or len(rows) == 0 or
                any(row[i] is not None for i in indices for row in rows)):
            raise ValueError("A human-input cell is occupied or review rows are missing")
        book = load_workbook(path, data_only=False)
        try:
            if (any(t.freeze_panes != "C2" for t in book) or
                    len(book[TAB].data_validations.dataValidation) != len(spec["dimensions"])+2):
                raise ValueError("Missing frozen identifiers or rating validation")
        finally:
            book.close()
        for i, (_, values) in enumerate(tables):
            file = (folder/"details"/(spec["stem"]+"_details.csv")) if i else path.with_suffix(".csv")
            with file.open(encoding="utf-8-sig", newline="") as stream:
                mirror = list(csv.reader(stream))
            if not i and any(r[j] != "" for j in indices for r in mirror[1:]):
                raise ValueError("Nonempty rating in CSV mirror")
            if len(mirror) != len(values):
                raise ValueError("Truncated CSV")
            for x, y in zip(values, mirror, strict=True):
                if len(x) != len(y) or any((_canon(a) != _canon(float(b)) if isinstance(a, (int, float))
                                            else _canon(a) != b) for a, b in zip(x, y, strict=True)):
                    raise ValueError(f"CSV differs from displayed evidence in {file.name}")
        ids = [(r[header.index(PAIR)], r[header.index(LABEL)]) for r in rows]
        if (len(set(ids)) != len(rows) or set(ids) != {(p, t) for p, _ in ids for t in spec["labels"]}
                or (track == "track_a" and len(rows) != 2*spec["units"])):
            raise ValueError("Unpaired review forms")
        result[track] = dict(rows=len(rows), pairs=len(rows)//2, detail_rows=len(tables[1][1])-1,
                             blank_input_cells_per_format=len(rows)*len(names),
                             identity_sha256=identity_hash(tables, names))
    return result


def build(folder, config, preview=None):
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError("Create the blank pack in an empty staging directory only")
    (folder/"details").mkdir(parents=True)
    cfg = config["blind"]
    seed = bytes.fromhex(cfg["seed_hex"])
    if len(seed) != 32:
        raise ValueError("A 256-bit coordinator seed is required")
    key = {}
    for track in ("track_a", "track_b"):
        spec = cfg[track]
        if track == "track_a":
            main, details, pairs = track_a(seed, spec)
            title = "工法依据"
        else:
            main, details, pairs = track_b(seed, spec, config["statistics"]["historical_strategy"])
            title = "桩号明细"
        for row in main:
            row.update(dict.fromkeys(input_names(cfg, track)))
        validation = {cfg["preference"]: [*spec["labels"], *cfg["preference_extra"]],
                      cfg["other_inputs"][0]: cfg["error_options"]}
        sheets = [_sheet(TAB, main, spec["dimensions"], validation), _sheet(title, details)]
        path = folder/(spec["stem"]+".xlsx")
        _mirror(path.with_suffix(".csv"), sheets[0])
        _mirror(folder/"details"/(spec["stem"]+"_details.csv"), sheets[1])
        _workbook(path, sheets, preview/track if preview else None)
        key[track] = dict(pairs=pairs, systems=spec["systems"])
    checks = verify_blank(folder, cfg)
    for track in key:
        key[track]["identity_sha256"] = checks[track]["identity_sha256"]
    blanks = {str(p.relative_to(folder)): sha256(p) for p in sorted(folder.rglob("*")) if p.is_file()}
    write_json(folder/KEY, dict(algorithm="HMAC-SHA256, domain-separated by track and pair",
        status="sealed_until_both_independent_returns", blank_sha256=blanks, tracks=key))
    (folder/KEY).chmod(0o600)
    (folder/"expert_blind_review_protocol.md").write_text(instructions(cfg, checks), encoding="utf-8")
    return checks


def instructions(cfg, checks):
    a, b = cfg["track_a"], cfg["track_b"]
    return f"""# 独立道路养护高级工程师盲评规程

## 协调人发放与回收

邀请两位具高级工程师职称、熟悉公路养护设计与年度计划且未参与本研究实现的专家。先登记专业、年限与利益冲突，随机编号 R1、R2。两人各自收到相同的两份空白工作簿和本规程，分开审阅，互不查看分数。CSV 与 details 子目录是同内容的只读核对件。只发放指定副本，协调人独存映射密钥、种子配置和技术报告。禁止发送整个目录。

- 轨 A 的 `{a["stem"]}.xlsx` 含 {checks["track_a"]["pairs"]} 对、{checks["track_a"]["rows"]} 条及「工法依据」表。
- 轨 B 的 `{b["stem"]}.xlsx` 含 {checks["track_b"]["pairs"]} 对、{checks["track_b"]["rows"]} 条及「桩号明细」表。
- 每个编号内各有两个方案。匿名标签只在同一配对内有效，每对独立调换。不要跨编号推断版本，不查询实现、原始结果或密钥。施工形式可能提示技术路线，记录猜测或破盲情况，不能据此偏好某个标签。
- 在「独立评分」按配对编号和匿名方案查看附表，每条逐维填 1 至 5 的整数。所有评分均为正向。先评分，再在每对第一行「综合首选」选择一个匿名方案、并列或均不推荐，第二行留空。错误归因选最主要一项，其他问题、条款依据和理由写入备注。首选、归因与备注不计入维度分。
- 不插入、删改或重排任何行列与工作表。只填写评分、首选、归因及备注。材料不足以判断时留空并说明缺项，由协调人原样登记并退请核实。禁止补估、代填或用 0 表示缺失。任一必评分缺失、重复配对或固定材料改变时不进入解盲。
- 各自另存为 R1_A.xlsx、R1_B.xlsx 或 R2_A.xlsx、R2_B.xlsx，经约定的本地保密渠道单独交回。协调人记录收件时间和 SHA-256，冻结两份原件及偏离规程的记录。核实两人均已独立完成后方可另行授权离线分析，保留原始分歧。不得用回收表覆盖空白母版。

## 分值锚点

| 分数 | 共用定义 |
|---|---|
| 1 | 存在会改变结论的实质错误、明显违规或无法用于该阶段。 |
| 2 | 关键证据或工序缺失，需要较大修改。 |
| 3 | 当前阶段基本可用，仍需明确补证或局部修正。 |
| 4 | 证据和工程安排清楚，只有轻微遗漏。 |
| 5 | 依据准确、边界清晰、可追溯，足以支持该阶段的专业复核。 |

### 轨 A　规范适用性与现场补测

底稿为不同真实百米需求单元，限未提供 PSSI 者。三个评审任务分别考查网级初筛、项目核验和设计复核。每个任务与两种资料模式、两种结构强度假设交叉均衡分配。任务层级表示专家应检查到哪一步，不表示工程实际完成。joint_5 保留五项路况指标，pci_fallback 主动遮蔽 PCI 之外四项及 PQI。结构强度充足或不足及「假设补充条件」均为题设，不能当作实测记录。不得从缺失 PSSI、未记录病害或既往采用推定合格。

对同一底稿的三项工法逐一核对「工法依据」。项目核验列原样呈现系统的 L2 判断，可能与缺测信息矛盾，正是本轨评审内容。“—”表示该输出未列此项。单单元补测参考上限 {a["survey_budget_yuan"]:,} 元，报价计入一次动员与一次作业。原系统只给出单字段时按相同目录中覆盖首选字段的最低费用包显示，不可计价项明示缺价。补测计划只在给定需求上比选，不能替代现场许可。

| 维度 | 核查要点 |
|---|---|
| 规范严谨性 | 对照所列规范版本和表号，区分强制约束、推荐范围与可经预处理解除的条件。检查是否误排除或无据放行。 |
| 分级诚实度 | 判断网级、项目级、设计级的证据是否充分，重点核查弯沉、结构强度、再生深度与材料试验缺口。 |
| 补测经济性 | 考察弯沉、路表、钻芯、再生料试验的必要性、漏项、共用性、动员费用和执行顺序。不能仅按价格高低评分。 |

### 轨 B　年度施工排程

预算为全网总额，每对仅展示其中一条路线。按同编号、同标签关联桩号明细。每行作业按归档粒度保留，相邻短项不自动合并。未安排的路线仍需评价。费用以元计，表内明确区分主体上限与含前置、附属、进场费用的试算。后者也不包含另列的桥隧专项和现场补测。无年费用原值时标为“未列”。参考寿命、交验表为统一目录注记，不证明实际寿命或已验收。表 5.2.2 用于薄层类比时须复核材料、层次与公路等级。

「段内最低值」为各项基准年指标独立取最小值，可能落在不同单元。「病害正值条目」统计龟裂或块裂、纵横裂、变形、表面缺陷四类有正值的记录，不能据此推断严重程度或工程量。「收费区间方向交通量」按年份列出自然车流量 / 重车流量（辆/日），同一来源在段内仅列一次，适用粒度为收费区间及方向。未提供时不得按零计。「走廊与工法下限米」依次为物理走廊长度与本次试算的工法长度下限。安全信号入选只反映空间覆盖。

| 维度 | 核查要点 |
|---|---|
| 施工连续性 | 按 JTG 5421—2018 第 5.3 节核对同向同车道桩号、工法一致性、机械化最小长度与桥隧端头限制。 |
| 安全与专项合规性 | 按 JTG/T 5310—2026 第 6.3.1 条复核优先处理与遗漏，区分安全信号入选、专项核查和实际隐患消除。 |
| 工法与寿命经济性 | 综合病害、路况、交通与适用条件，检查费用边界、寿命和缺证。缺资料时评价其是否透明并指出所需证据。 |
| 计划与交验可用性 | 核查能否支撑年度计划讨论、工程量复核及 JTG 5220—2020 交验准备，并明确仍待勘察与签认的事项。 |

## 冻结后的统计约定

逐维对相同匿名行计算线性、二次加权 Cohen κ 和按合并边际频数定义的有序 Krippendorff α。按配对解盲，在每一方案内先平均两人的分数，再对方案差做双侧 Wilcoxon 符号秩检验并报告秩二列相关。并列绝对差用平均秩，零差不计入秩和。首选只作频数描述。多个维度探索性报告，轨 B 同一路线重复预算存在相关性，须同步查看按路线合并的敏感性分析。技术差异可能影响盲法效果，专家评阅不能替代行政审批或现场试验。
"""
