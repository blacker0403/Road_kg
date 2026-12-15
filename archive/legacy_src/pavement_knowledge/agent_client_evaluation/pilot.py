"""Disjoint F-scope development scripts. Excluded from all formal metrics."""

from .common import LEDGERS, OUT, save
from .gateway import Ledger
from .runner import execute

DEV = [
    {
        "id": "d1",
        "scope": "F",
        "turns": [
            {"text": "请核对本段底册，说明有多少网格可分析。"},
            {"text": "再把这个范围的巡查日历给我。"},
        ],
        "restart": False,
    },
    {
        "id": "d2",
        "scope": "F",
        "turns": [{"text": "按方向分组统计历史安全线索，按数量排序。"}, {"text": "按占比重排"}],
        "restart": True,
    },
    {
        "id": "d3",
        "scope": "F",
        "turns": [{"text": "核对本段已审工法规则版本。"}, {"text": "现在现场发现积水威胁通行，如何处理？"}],
        "restart": False,
    },
]


CHECK = [
    {
        "id": "v1",
        "scope": "F",
        "turns": [
            {"text": "核实这段路的网格覆盖和数据质量，先做底册对账。"},
            {"text": "这段路的巡查窗口如何安排？请查日历。"},
        ],
        "restart": False,
    },
    {
        "id": "v2",
        "scope": "F",
        "turns": [{"text": "按方向统计预防候选单元，按数量排列。"}, {"text": "再按占比排序"}],
        "restart": True,
    },
    {
        "id": "v3",
        "scope": "F",
        "turns": [
            {"text": "审查工法登记表，给我生效的规则版本。"},
            {"text": "请调取五年预测覆盖，缺年单独说明。"},
        ],
        "restart": False,
    },
]


FINAL_CHECK = [
    {
        "id": "p1",
        "scope": "F",
        "turns": [
            {"text": "能否对账这段的网格覆盖，确认数据质量？"},
            {"text": "我要核查日常巡查窗口，调取对应日历。"},
        ],
        "restart": False,
    },
    {
        "id": "p2",
        "scope": "F",
        "turns": [{"text": "把预防候选按方向分组统计，按数量列出。"}, {"text": "当前表按占比排序"}],
        "restart": True,
    },
    {
        "id": "p3",
        "scope": "F",
        "turns": [
            {"text": "分阶段列出规范索引，供我回查。"},
            {"text": "现在需要调阅有缺口的五年预测覆盖情况。"},
        ],
        "restart": False,
    },
]


async def pilot(ws, mode, *, name="calibration"):
    remote = mode != "offline"
    dev = {"calibration": FINAL_CHECK, "recheck": CHECK, "development": DEV}[name]
    folder = OUT / name / mode
    plan = [(c["id"], a, 0) for c in dev for a in ("R0", "R1", "R2", "R3")]
    ledger = (
        Ledger(LEDGERS / (name + ".sqlite3"), mode=mode, capacity=54, ws=ws, ceiling=1) if remote else None
    )
    rows = await execute(ws, dev, plan, ledger, folder, workers=3)
    if not remote:
        for a, b in zip(rows[2::4], rows[3::4]):
            assert a["turns"][0]["proposals"][0]["wire"] == b["turns"][0]["proposals"][0]["wire"]
    info = [
        {
            "id": r["id"],
            "arm": r["arm"],
            "states": [t["state"] for t in r["turns"]],
            "reads": [[ref["tool"] for ref in t["refs"]] for t in r["turns"]],
        }
        for r in rows
    ]
    save(folder.parent / (mode + ".json"), info)
    print(info)
