"""Keep route aliases, counts and conversation separate from local engineering records."""

import re
from collections import Counter

from .model import Pause
from .workspace import LISTS

DOMAIN_TERMS = set(
    """Novachip Superpave Microsurfacing Micro Slurry Asphalt Mastic Surface Seal Overlay Milling
    Rutting Cracking Raveling Pothole Friction Roughness Deflection Bitumen Emulsion Polymer Epoxy
    Concrete Cement Binder Aggregate Drainage Shoulder Preventive Corrective Rehab Maintenance Pavement
    Highway Bridge Tunnel Joint Crack Patch Grind Reclaim Recycle Thinlay Ultrathin Coldmix Hotmix Warmmix
    AASHTO ASTM LCCA EUAC OGFC SMA SBS SBR RAP CIR HIR FDR UTAC ECA FWD IRI MTD PCI PQI RQI RDI PBI SRI
    PWI MQI JTG""".lower().split()
)

MOBILE = re.compile(r"1[3-9]\d(?:[\s\-－]*\d{4}){2}")
JTG_STD = re.compile(r"(?i)(?<![A-Za-z0-9])JTG(?:-T)?\s*[A-Z]?\s*\d{2,4}(?:[.-]\d{1,2})?\s*[-—–－]\s*(?:19|20)\d{2}(?!\d)")
PUBLIC_TITLE = re.compile(
    r"《(?=[^《》]{2,40}(?:规范|标准|指南|规程|手册|定额|办法)》)"
    r"((?:JTG(?:-T)?\s*[A-Z]?\d{2,4}(?:[.-]\d{1,2})?(?:[-—–－](?:19|20)\d{2})?\s*|"
    r"(?:高速公路|公路|城镇道路|城市道路|沥青路面|水泥混凝土路面))"
    r"(?:公路|高速|工程|道路|城镇|沥青|水泥|混凝土|路面|路基|养护|预防性?|维修|修复|改造|"
    r"技术|状况|评定|评价|设计|施工|质量|检验|试验|检测|现场|管理|安全|作业|交通|设施|"
    r"桥梁|桥涵|隧道|日常|预算|概算|编制|决策|性能|材料|再生|病害|处治|与|及)*"
    r"(?:规范|标准|指南|规程|手册|定额|办法))》"
)


def redact(ws, text):
    if MOBILE.search(text):
        raise Pause("请删除手机号码。")
    text = re.sub(r"(?i)JTG[_/]T\s*", "JTG-T ", text.strip())
    # 城镇道路 and 城市道路 are technical terms only inside a verified public title.
    if re.search(r"[省市县区镇村街]道", PUBLIC_TITLE.sub(" ", text)):
        raise Pause("请删除疑似地址。")
    text = PUBLIC_TITLE.sub(lambda m: re.sub(r"-(?=\d{4}(?!\d))", "—", m[1]), text)
    if (
        not text
        or len(text) > 600
        or any(
            token.lower() not in DOMAIN_TERMS
            for token in re.findall(r"[A-Za-z0-9]{12,}|[a-zA-Z]{5,}", text)
        )
        or re.search(
            r"公司|分局|管理处|集团|项目部|有限公司|承包|@|https?://|[/\\][\w.]+[/\\]|文件路径|身份证|电话|联系人|"
            r"合同号|工程编号|项目编号|[字号]文|条文原文|《|》|第.{1,10}条规定|[\t\r]|"
            r"(?i:\b(?:P|H[1-4]|N|DIST|CREF|SREC|O|TRT)[-_]\w+)",
            text,
        )
    ):
        raise Pause("请仅输入脱敏的任务意图，去掉单位、人名、联系方式、编号、原表和条文原文。")
    for r in ws.routes.values():
        if r["owner"] in text:
            raise Pause("请删除单位名称。")
        text = text.replace(r["name"], ws.aliases[r["route_id"]])

    def alias(m):
        hits = ws.scopes(m[0])
        return ws.aliases[hits[0]] if hits and len(hits) == 1 else "所选路段"

    names = {r["name"].split()[0] for r in ws.routes.values()} | {"新阳"}
    text = re.sub(
        "|".join(sorted(names, key=len, reverse=True)) + r"|(?<![a-zA-Z])[GS]\d{1,5}(?!\d)",
        alias,
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"[KkＫｋ]\s*\d+\s*[+＋]\s*\d+(?:\.\d+)?(?:\s*[至到—–~～-]\s*[KkＫｋ]?\s*\d+\s*[+＋]\s*\d+)?",
        "选定位置",
        text,
    )
    text = re.sub(r"(?:上行|下行)?\s*[A-Fa-f]\s*车道", "选定车道", text)
    text = re.sub(
        r"[￥¥]?\s*[\d,.，]+(?:\s*[-至到~～—–]\s*[￥¥]?[\d,.，]+)?\s*(?:亿元|万元|千元|元|万|块钱|块)",
        "指定金额",
        text,
    )
    text = re.sub(r"[￥¥]\s*[\d,.，]+", "指定金额", text)
    text = re.sub(
        r"(?i)(?:预算|单价|造价|价格|金额|经费|费用|总额|资金)(?:调整为|改成|改为|是|为|到|约|降到|增加|减少|[:：\s])*[\d,.，]+",
        "指定金额",
        text,
    )
    text = re.sub(r"[一二三四五六七八九十百千万亿两零点]+(?:元|块钱)", "指定金额", text)
    if re.search(r"[_/\\￥¥]|\d+\s*[+＋]\s*\d+|[0-9]{3,}[-－][0-9]{3,}", JTG_STD.sub(" ", text)):
        raise Pause("任务含疑似标识、地址或文件内容，请改写为简短脱敏问题。")
    return re.sub(r"\d{5,}", "已隐藏", text)


def memory_answer(ws, answer):
    """Keep a safe preview or omit the prose entirely. Never truncate a sensitive token first."""
    try:
        return redact(ws, re.sub(r"\[E\d+\]", "", answer))
    except Pause:
        return ""


def summarize(ws, op, t, result):
    """No free-form tool answers, identifiers, prices, unit records or locators on the wire."""
    key = op.tool
    data = {"tool": key, "flags": result["signals"]}
    scope = ws.scope(t.route)
    routes = [ws.routes[k] for k in scope]
    if result.get("professional"):
        count = len(result["rows"])
        data["核查"] = {k: result["professional"][k] for k in ("verified", "failed", "roles", "routes")}
        if "annual" in result:
            summary = result["annual"]["summary"]
            data.update(合计=summary["totals"], 缺预测年份=summary["missing_years"])
        elif "coverage" in result:
            data.update(网格=result["coverage"]["grid"], 分类=result["coverage"]["counts"])
        elif "demand" in result:
            data.update(核查事项=result["demand"]["actions"], 参考表="工程待审")
        elif key == "compare_methods" and "partial_investigation" not in result["signals"]:
            data.update(工法状态=Counter(r["screen"]["screen"] for r in result["rows"]))
        elif key == "rank_group":
            data.update(候选数=count, 排序条件核齐="ranking_pending" not in result["signals"])
        elif key == "check_register":
            data.update(登记项数=count, 状态="待复核")
        elif key == "compare_schedule":
            data.update(
                安排项数=count,
                缺上年执行=bool({"availability_unverified", "missing_resources"} & set(result["signals"])),
            )
        elif key == "lookup_rule":
            data.update(已审规则数=count, 命中状态="已命中已审规则" if count else "未命中")
        elif key == "group_gaps":
            data.update(待补材料数=count, 状态="需补件")
        elif key == "check_counterevidence":
            data.update(反证项数=count, 需现场核验="site_receipt_required" in result["signals"])
        elif key == "find_cases":
            data.update(参考案例数=count, 性质="仅供类比参考")
        elif key == "trace_source":
            data.update(来源条目数=count, 本地原表可追溯=bool(result.get("sources")))
        elif key == "check_cost":
            data.update(核价条目数=count, 量价状态="参考待核定")
        elif key == "compare_options":
            data.update(方案数=count, 互斥=True)
        else:
            data.update(本地行数=count)
    elif key == "standards":
        data["定位索引"] = [
            [
                stage,
                doc if doc.startswith("JTG") else "配套管理文件",
                pos.split("PDF")[0].split("。")[0] if doc.startswith("JTG") else "见本地索引",
            ]
            for stage, doc, pos in (r["cells"] for r in result["rows"])
        ]
    elif key == "overview":
        data["按路段"] = {
            ws.aliases[r["route_id"]]: {
                "网格": r["grid"],
                "可分析": r["operational"],
                "历史安全线索": r["actions"].get("safety_recheck", 0),
                "其他路面": r["counts"].get("other_pavement", 0),
                "预防候选": len(r["project_ids"]),
                "质量隔离": r["counts"].get("quality_blocked", 0),
            }
            for r in routes
        }
    elif key in LISTS:
        units = ws.items(key, t.route)
        data.update(
            总数=len(units),
            已列=len(result["rows"]),
            按路段=Counter(ws.aliases[u["route_id"]] for u in units),
        )
    elif key in ("detail", "methods"):
        u = ws.units.get(t.ref)
        if u and u["route_id"] in scope and not set(result["signals"]) & {"isolated", "need_selection"}:
            data.update(
                历史病害=sorted(
                    {
                        d["name"]
                        for d in u["distress"]
                        if d["name"] in {"龟裂", "坑槽", "纵裂", "松散", "横裂", "块状裂缝"}
                    }
                ),
                复核事项=[
                    k
                    for k in u["actions"]
                    if k
                    in (
                        "safety_recheck",
                        "rehab_review",
                        "repair_inspection",
                        "decline_review",
                        "preventive_review",
                    )
                ],
                本地原表可追溯=bool(result["sources"]),
            )
            if key == "methods":
                data.update(互斥备选数=len(result["rows"]), 量价="未核定")
    elif key == "annual":
        data.update(
            候选=sum(len(r["project_ids"]) for r in routes),
            核验列入=sum(len(r["selected"]) for r in routes),
            待核=["上年执行", "最新实测", "量价与签认", "资金", "施工", "交通", "环保"],
        )
    elif key == "daily":
        data.update(
            假设巡查与检查窗口=len(result["rows"]), 局部维修复查记录=sum(r["repair_items"] for r in routes)
        )
    elif key == "materials":
        data.update(份数=len(result["rows"]), 类别=["规划", "年度评定", "年度计划", "上年执行"])
    elif key == "rolling":
        data.update(
            规划期=ws.s["years"],
            缺预测年份=sorted(
                {r["year"] for r in ws.s["rolling"] if r["route_id"] in scope and not r["scenarios"]}
            ),
        )
    elif key == "trial" and result["rows"]:
        data.update(
            共用通道有条件建议数=int(result["rows"][0]["cells"][1]),
            换期有条件建议数=int(result["rows"][1]["cells"][1]),
            换期后存在缺口=float(result["rows"][1]["cells"][4]) < 0,
        )
    elif key == "query":
        aliases = {r["name"]: ws.aliases[r["route_id"]] for r in routes}
        data["查询"] = op.model_dump(exclude_none=True)
        data["有匹配的组数"] = result["population"]["matched_groups"]
        data["无匹配的组"] = [
            aliases.get(r["cells"][0], r["cells"][0])
            for r in result["rows"]
            if not r["metrics"]["matched_units"]
        ]
        data["合计符合"] = result["population"]["matched_units"]
        data["行别名"] = [f"g{i}" for i in range(1, len(result["rows"]) + 1)]
        data["单位"] = result["population"]["unit"]
        data["各组_符合_可分析_占比_缺测"] = [
            [aliases.get(r["cells"][0], r["cells"][0]), *r["cells"][1:]] for r in result["rows"]
        ]
    return data


def restore(ws, text):
    # Expanded names also cover lists such as 路段B、F、G without altering lane designators.
    text = re.sub(
        r"路段[A-Z](?:[、，,和及与][A-Z](?![A-Za-z0-9]|车道))+",
        lambda m: re.sub(r"([、，,和及与])([A-Z])", r"\1路段\2", m[0]),
        text,
    )
    for k, alias in ws.aliases.items():
        text = text.replace(alias, ws.routes[k]["name"])
    return text
