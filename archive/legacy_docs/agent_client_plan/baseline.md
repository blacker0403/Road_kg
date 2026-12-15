# 六阶段方案的当前基线

[返回总方案](README.md) · [验收表](acceptance.md)

2026-12-13 在项目独立环境离线核对。以下是**旧客户端和既有试排程序的实测**，用来确定开发起点。没有运行 C1～C6 新功能，没有向 DeepSeek 发送请求。

## 1. 当前正确的结果和已复现的缺口

[客户端原有测试](../../tests/agent_client/test_client.py)共 24 项通过，有 3 条 jieba 转义警告。H4 登记版为 `9ade9a628cb8d594f43b4e3d`，核对前后 `snapshot.json` 的 SHA-256 均为 `e8be9f3c14f545e3406c82c86278321453328e467874056c4c3e7771786d3a8f`。这次仅比较该快照，不将其解释为对整个仓库的完整性审计。

**一个优先修复的缺口。** 在同一份真实分组回执上，将“广云的交集数量比新博多”转换为客户端使用的路段别名，直接送入 `checked_answer`。当前函数返回 `withheld=False`，即没有拦截这个故意颠倒关系的句子。此项是校验器反例，不是一次真实模型答错的记录。旧测试验证了虚构百分比和总组数等问题，尚不能证明比较对象、口径和方向均正确。

对安全复核线索与预防候选取交集，7 个管养段中 5 个命中，共 95 个单元。下表来自当前快照的只读核对，分母均为所在管养段的全部可分析单元。车道公里另用 `road_km(per_lane=True)` 计算原区间并集，未把单元数直接乘以 0.1。长度栏用于开发核对，现行客户端的 `query` 未提供长度排序选项。

| 命中管养段 | 满足单元 / 可分析单元 | 单元占比 | 返回示例数 | 满足 / 可分析车道公里 |
|---|---:|---:|---:|---:|
| 广云 G80 | 23 / 758 | 3.03% | 23 | 2.300 / 75.808 |
| 新博 G0422 | 62 / 2,156 | 2.88% | 40 | 6.200 / 215.560 |
| 云罗 G2518 | 7 / 2,292 | 0.31% | 7 | 0.700 / 229.470 |
| 云罗 S51 | 2 / 1,092 | 0.18% | 2 | 0.200 / 109.208 |
| 河惠莞 S6 | 1 / 6,076 | 0.02% | 1 | 0.100 / 607.788 |

按占比排序第二行是新博，按数量排序第二行是广云。新博回执只附 40 个例子，却有 62 个命中单元。分别用于验证 C1 的原表指代、C2 的全体统计和 C3 的选择性补查。上述长度是快照可分析范围，不能当作正式应评里程。

## 2. 五份既有假设试排的重放

逐份读取[两处示例的试排输入](../../results/research/agent_h4_scenarios/9ade9a628cb8d594f43b4e3d/README.md)，调用 `AnnualTrial` 与 `simulate`。五份返回对象与相应 `*_result.json` 均相等，并由净额、工程费、加强日常费再验余额。数值均为演算，不代表实际批复或结算。

| 输入 | 整体状态 | 乙的状态 | 余额（元） |
|---|---|---|---:|
| conflict | review_required | deferred | 23,375.00 |
| shift | conditional_only | conditional_suggestion | 0.00 |
| shortfall | resource_gap | deferred | −1,000.00 |
| reprice | resource_gap | return_for_review，转 A3 | −1,000.00 |
| incomplete | review_required | initial_pending_survey | 23,375.00 |

特别注意两个情况。相同余额可以对应不同的补查状态。某一项已有条件建议，整体仍可能存在资金缺口。C4 必须同时展示项目状态与资金池状态。

## 3. 复核命令

在仓库根目录运行。测试使用临时目录和离线替身。如果当前登记版本已经变更，下面的固定版本断言会停止，届时应另建基线，不能在新数据上强求旧数字。

```bash
environments/agent/.venv/bin/python -B -m pytest -q -p no:cacheprovider --basetemp="$(mktemp -d)/client" tests/agent_client
```

```bash
environments/agent/.venv/bin/python -B - <<'PY'
from pathlib import Path
from hashlib import sha256
from decimal import Decimal
import json
from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent.inventory import ACTIVE
from pavement_knowledge.agent.portfolio import road_km
from pavement_knowledge.agent_client.conversation import checked_answer, Turn
from pavement_knowledge.agent_client.context import summarize
from pavement_knowledge.agent_client.model import Choice, Operation
from pavement_knowledge.agent_client.workspace import Workspace

w = Workspace(Path.cwd())
version = "9ade9a628cb8d594f43b4e3d"
assert w.folder.name == version and w.current(), "请使用对应的登记版"
snapshot = w.folder / "snapshot.json"
before = sha256(snapshot.read_bytes()).hexdigest()
q = Operation(tool="query", group="route", filters=["safety", "projects"], sort="ratio")
rows = w.query(q, "")["rows"]
print("登记版", version, "快照", before)
print("前两行", [r["cells"] for r in rows[:2]])
print("组数/命中/交集", len(rows), sum(int(r["cells"][1]) > 0 for r in rows),
      sum(int(r["cells"][1]) for r in rows))
for row in rows:
    name,n,d,p,_ = row["cells"]
    rid, = [k for k,v in w.routes.items() if v["name"]==name]
    units = [u for u in w.units.values() if u["route_id"]==rid and u["status"] in ACTIVE]
    hits = [u for u in units if "safety_recheck" in u["actions"] and u["project_id"] in w.projects]
    assert (len(hits),len(units)) == (int(n),int(d))
    def length(items):
        return road_km([(u["route_id"],u["direction"],u["lane"],u["start_m"],u["end_m"])
                        for u in items], per_lane=True)
    if hits:
        print(name, n, d, p, "例数", len(row["examples"]), "车道公里", length(hits), length(units))
# 只把故意颠倒的数量关系送入旧版末端校验函数，不调用模型。
aliases = {r["name"]: w.aliases[k] for k,r in w.routes.items()}
wrong = aliases["广云 G80"]+"的交集数量比"+aliases["新博 G0422"]+"多。[E1]"
report = w.query(q, "")
f = summarize(w, q, Turn(plan=version), report)
_, withheld = checked_answer({"choice":Choice(answer=wrong), "messages":[],
                              "results":[{"result":report}], "facts":[f]})
print("旧校验是否拦下颠倒关系", withheld)
base = Path("results/research/agent_h4_scenarios") / version
for key in ("conflict","shift","shortfall","reprice","incomplete"):
    t = AnnualTrial.model_validate_json((base / (key+".json")).read_bytes())
    res = simulate(t,w.s)
    assert res == json.loads((base/(key+"_result.json")).read_text())
    assert res["kind"]=="hypothesis_only" and res["released"] is False
    a, = res["ledgers"].values()
    assert Decimal(a["available_yuan"])-Decimal(a["engineering_yuan"])-Decimal(
        a["enhanced_yuan"])==Decimal(a["remaining_yuan"])
    print(key, res["status"], a["remaining_yuan"],
          [(v["status"],v["next_role"]) for v in res["lines"].values()])
assert sha256(snapshot.read_bytes()).hexdigest() == before
PY
```

这段复核代码用于记录当前实现的行为。后续应把旧版错误改成期望拦截的回归断言，另用独立样本检验泛化。这里没有测试浏览器、断电、跨线程权限、真实模型质量或工程适用性。


## 4. 新增的回流边界小试

在内存中复制 shortfall 示例，仅修改甲的 finding 字段，其余假设不变。此次是合成控制测试，无真实补测。核对时间与第 1 节相同。七次返回如下。

| 甲的变化 | 首个专业去向 | 甲的状态 | 试排账面余量 |
|---|---|---|---:|
| new_measurement | A1 | return_for_review | 16,750.00 |
| cause | A2 | return_for_review | 16,750.00 |
| method、price、quantity、budget，逐项独立测试 | A3 | return_for_review | 各 16,750.00 |
| window | A4 | conditional_suggestion | −1,000.00 |

前六次样例都没有占用甲的原工程费，乙仍因资金不足暂缓。假设的两笔加强日常各 1,000 元，18,750 元净额扣掉这两笔得到 16,750 元。这个数只能解释现有试排占用，甲复核后的新工程量和费用尚未确定。最后一次仅变化标记，实际窗口列表未修改，不能据此推断已解决交通冲突。

```bash
environments/agent/.venv/bin/python -B - <<'PY'
from pathlib import Path
from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent_client.workspace import Workspace
w=Workspace(Path.cwd())
origin=Path('results/research/agent_h4_scenarios')/w.folder.name/'shortfall.json'
for change in ['cause','new_measurement','price','quantity','method','budget','window']:
    t=AnnualTrial.model_validate_json(origin.read_bytes())
    data=t.model_dump()
    data["items"][0]["finding"]=change
    res=simulate(AnnualTrial.model_validate(data),w.s)
    a,=res["ledgers"].values()
    print(change,res["status"],a["remaining_yuan"],[(l["status"],l["next_role"],l['gaps']) for l in res["lines"].values()])
PY
```

该命令需要与第 1 节相同的登记版和试排目录。注意修改资金池中的实际假设数值与给某一项目标记“原预算依据有变”会触发不同流程，详见 [C4](04_scenarios.md)。


## 5. 可以直接沿用的旧回归入口

为确认计划引用的旧能力确实能在当前环境工作，本次另执行下面的组合测试，**330 项通过，3 条 jieba 转义警告**。其中包含第 1 节的 24 项，不能重复相加。该组合是按设计关注点选取的旧测试子集，未运行六阶段新用例。

| 对应阶段 | 已有可用回归 | 仍须新增 |
|---|---|---|
| C1 | [H0 运行时](../../tests/agent/test_runtime.py)与[客户端](../../tests/agent_client/test_client.py) | 服务端对话、分组视图、双窗口、浏览器补读、偏好删除 |
| C2、C3 | [提案约束](../../tests/agent/test_contracts.py)、现有脱敏及多轮动作 | 主张关系、跨轮重绑、任务中改口、局部交付、动态技能 |
| C4 | [年度试排](../../tests/agent_h4/test_annual_trial.py)、[项目分区](../../tests/agent_h4/test_plan_library.py) | 情景树、父版竞争、核算差异、跨情景导出 |
| C5 | [取证](../../tests/agent_h1/test_evidence.py)、[需求](../../tests/agent_h2/test_needs.py)、[投资与组合](../../tests/agent_h3/) | 受限工具桥接、跨专业并发和前端闭环 |
| C6 | [评价与计量](../../tests/agent_evaluation/) | 新任务协议、留出隔离、模型提案和最终成稿分别计分、独立盲评 |

```bash
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/agent" \
  tests/agent_client tests/agent/test_contracts.py tests/agent/test_runtime.py \
  tests/agent_h1/test_evidence.py tests/agent_h2/test_needs.py \
  tests/agent_h3/test_economics.py tests/agent_h3/test_ranking.py tests/agent_h3/test_portfolio.py \
  tests/agent_h4/test_annual_trial.py tests/agent_h4/test_plan_library.py \
  tests/agent_evaluation/test_measurement.py tests/agent_evaluation/test_controls.py
```

