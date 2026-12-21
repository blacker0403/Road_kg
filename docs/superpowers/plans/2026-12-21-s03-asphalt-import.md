# S03 沥青检测原表导入与核查 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让资料员将多份原表合成一个能追溯、可撤回的项目版本。

**Architecture:** 本地解析器和合并器产出可重算的预检快照。独立的版本服务持有项目、原件及确认权，供既有 S02 只读执行器按版本消费。前端从实际服务回执展示步骤与差异。

**Tech Stack:** Python、openpyxl、SQLite、DuckDB、FastAPI、原生 HTML/CSS/JavaScript、pytest 和 Playwright，复用仓库环境。

**Spec:** [S03 沥青检测资料导入与核查](../specs/2026-12-21-s03-asphalt-import-design.md)

## Global Constraints

- 只做沥青。只纳入经确认的沥青检测资料。显式非沥青不可覆盖，未知待核，资料不齐时允许交付可核查子集。
- 每个 XLSX 或 UTF-8 CSV 原件上限 100 MiB，沿用展开与表格尺寸保护。隐藏表不自动选用。原件只读，保留所有来源。
- A1 盘点、A2 映射建议、A3 全量预检与查数均无正式写权限。每轮最多两次内网 Qwen 请求，只发受控词汇和类型。模型离线仍可本机操作。
- 人工确认绑定目标项目、基版、原件摘要、选表、映射、排除及决定、预检结果。取消或过期不发布，重提同一确认只返回同一回执。
- 代码仅增量放在 agent_s03 目录。保留 S02、V5.5、冻结数据、原清单、锁文件、环境及试验改动。测试用合成数据、临时状态和模拟传输，禁止外部模型调用。
- 只做资料版本、来源与既有只读查询。禁止预测、自动养护建议、签发和远程发布。

---

## 实施边界

解析模块、版本服务与用户界面按依赖顺序分别交付。每一块在隔离工作树先运行失败用例，补最小实现，再跑该块回归、自审并单独提交。下列接口为模块边界，字段可增补。每次测试使用 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src uv run --offline --no-sync python -B -m pytest -q -o addopts='' -p no:cacheprovider --tb=short -W error::FutureWarning`，指定独立临时 `--basetemp`。

### Task 1 本机盘点、字段决策和全量清洗

**Files** 仅新增 `src/pavement_knowledge/agent_s03/{__init__,inventory,cleaning}.py` 与 `tests/agent_s03/test_cleaning.py`。按职责可在相同包拆出合并、字段与解析模块及专测。无 HTTP、持久化与模型调用。

**Interfaces** 从 `agent_s03` 导出以下接口，返回纯 JSON 可序列化字典。数据错误使用无路径的 `ValueError`。`files` 是服务端构造的 `{file_id: Path}`，`inspect_file(path: Path, file_id: str, name: str, dictionary: dict | None = None) -> dict` 接收受控路径、文件 ID、原文件名和项目字典。`preview(files: dict, sheets: list[dict], existing: list[dict] | None = None) -> dict` 是确定性本地函数，重算选择的物理表，existing 为该项目基版 facts。`FIELDS: dict[str,str]` 是字段键与中文标签，沿用 V5.5 的 `route_id, raw_section, direction_code, lane_code, start_m, end_m, as_of_year, pavement_type, pci_standard_t` 等稳定键。`apply_edits(sheets: list[dict], sheet_id: str, edits: dict, *, batch: bool = False) -> list[dict]` 不覆盖输入。`dictionary_for(sheets: list[dict]) -> dict` 提取可复用于该项目同结构的人工映射，限字段和单位，不学习行或项目事实。完整接口与示例写入任务报告供下游消费。

- [ ] 先写并运行 `tests/agent_s03/test_cleaning.py`，验证以下最小案例因缺失实现失败。再加入两份 XLSX（含多个工作表、隐藏表、汇总、中文异名、米/公里、K+m）、CSV 物理行、末行超出抽样、零、公式、冲突、混合材质、修补后与重复值案例，逐个先红后绿。

```python
def test_zero_and_duplicate(tmp_path):
    from pavement_knowledge.agent_s03 import inspect_file, preview
    path = tmp_path / "表.csv"
    line = "G1,上行,1,12000,12100,2025,沥青,0\n"
    path.write_text("路线,方向,车道,起点(m),终点(m),检测年,路面类型,标准PCI\n" + line * 2, encoding="utf-8")
    inventory = inspect_file(path, "f1", path.name)
    view = preview({"f1": path}, inventory["sheets"])
    assert (view["summary"]["added"], view["summary"]["duplicates"]) == (1, 1)
    assert view["facts"][0]["pci"] == 0
    assert len(view["facts"][0]["sources"]) == 2
```

- [ ] A1/A2 先调用 V5.5 可复用的 `sources._file`、`sheet_import.inspect_file`、`import_checks` 及字段别名等受保护读取逻辑，保证文件名、格式、压缩展开、行列、单元格与实际物理尺寸检查，读取后关闭文件。输出 `{file_id,name,sha256,sheets}`。表对象至少含 `id,file_id,name,sheet_name,sha256,role,selectable,selected,columns,mapping,candidates,issues,signature,locked,rows`，含预估年份、范围、单位和理由，兼容 `import_advice.analyze`。封面和非检测资料列明用途。无法安全解析时明确说明，不能静默丢行。缺失单位或未知口径须提示。只凭文件名年份不可自动覆盖检测年。
- [ ] A2 的 `edits` 支持 `selected,mapping,stake_unit,year,locked`、逐行排除、注明依据的材质补充及逐组冲突采信。定义并报告具体结构。服务端拒绝欺骗性字段绑定和非法键，不把显式水泥、修补后 PCI、预测或分级改为沥青实测。相同签名按列应用，锁定与已有人工修改优先。验证重复表头、错误列、相互矛盾映射、同结构跳过锁定、字典隔离。
- [ ] A3 用 `(管理段, 路线, 方向, 车道或原粒度, 起终桩, 检测期, 指标口径)` 区分事实。含 0 的实测保留。空白、未检、未提供、无效、公式不可用与冲突分开。单位换算保留原值、原单位、物理行列、转换版本和来源 ID。未知材质待核，非沥青只留排除定位。显式排除和采信不删除原始出处。相同值合并所有来源，同位置异值给出双方及修正入口，追加时与基版一起核对。粒度重叠通过区间边界分割核量，方向汇总和明细不能双计，有效里程须注明统计口径，可比年份须按同范围判定。
- [ ] 结果至少返回 `{summary,facts,issues}`，summary 含 `added,duplicates,excluded,unknown,conflicts,effective_m,years`，另列受影响行数、最少修正项和可比年。facts 为合并后的全量版本，单项至少含 `id,route,direction,lane,start_m,end_m,year,pci,state,sources`，每个来源至少有 `file_id,file,sha256,sheet,row,column,cell,raw_value,unit,transform`。附有其他实测指标或独立时间字段时分开保留，缺省信息不得补造。确认 issues 可定位所有受影响行。测试现有版追加、完全重放不加贡献、局部重叠、多路线、不同方向、分车道、日期和原行追溯。
- [ ] 跑 `tests/agent_s03`，要求测试全绿、无额外输出。自审 `git diff --check`，仅暂存自有模块与测试并提交 `feat(s03): inspect and reconcile asphalt survey sources`。

### Task 2 草稿、一次性确认、回执、恢复与 S02 查询

**Files** 仅新增 `src/pavement_knowledge/agent_s03/{store,server,facts}.py` 和所需的同包模块，`scripts/agent_s03/run_workbench.py`，`tests/agent_s03/test_store.py`、`test_server.py` 及同目录的查询与传输专测。应用不需要已有 UI 文件也能初始化。浏览器资产由 Task 3 创建。

**Interfaces** 从 `agent_s03` 导入 `inspect_file(path,file_id,name,dictionary)`、`apply_edits(sheets,sheet_id,edits,batch=False)`、`dictionary_for(sheets)`、`preview(files,sheets,existing)`、`FIELDS`。以实际已审实现的字段为准。在 `agent_s03.server` 导出 `build_agent(state_dir, mode="offline")` 与 `create_app(agent)`，agent 支持 `close()`；命令支持 `--state-dir`、`--mode offline|qwen`、`--port`，仅 127.0.0.1，端口默认 8787，状态默认用户资料目录 RoadAgent/S03，独立于 S02。前端使用 `/agent_s03/`、`/api/s03/bootstrap`，其余 JSON 接口统一 `/api/s03`，鉴权头 `X-S03-Token`。报告列出全部路由、请求和响应范例、错误恢复、启动方式。

- [ ] 先以 `tests/agent_s03/test_server.py` 运行以下用例，确认导入模块的预期失败，再补真实合成文件、临时本地状态与模拟模型。所有写入显式请求、严格类型和授权，未知键失败。对重复提交、过期、并发等先观察失败，再补功能。

```python
def test_loopback_and_empty_state(tmp_path):
    from fastapi.testclient import TestClient
    from pavement_knowledge.agent_s03.server import build_agent, create_app
    agent = build_agent(tmp_path)
    try:
        with TestClient(create_app(agent), base_url="http://127.0.0.1:8787",
                        client=("127.0.0.1", 12000)) as c:
            boot = c.get("/api/s03/bootstrap").json()
            assert boot["token"] and boot["projects"] == []
            assert c.post("/api/s03/drafts", json={"name": "演练"}).status_code == 403
    finally:
        agent.close()
```

- [ ] 服务端生成草稿 ID、项目 ID、版本号、文件 ID，原名只用于显示。新建或追加时只暂存，正式目录不出现空项目。按单文件分次有界接收二进制，校验真实数据、声明长度和 100 MiB 上限，阻止路径逃逸。沿用 V5.5 `same_origin`、peer/host 和 CSP 保护，不继承普通 JSON 对原表的 64 KiB 限制。避免表格内容、绝对路径、令牌和推理进入错误、访问日志或事件。禁止复用外部模型配额，模式 qwen 仅经 `agent_s02.planner.make_model(agent_s02.server.TRIAL)`。
- [ ] 提供盘点、默认分析、编辑、预检、恢复草稿、取消、显式确认和回执重读接口。按签名复用 `import_advice.analyze` 的脱敏结果，建议只供选择，保护人工决定。限制每轮实际模型请求至 2 次并显示真实次数、失败和回退。可只盘点。实际阶段事件带对象、时间、序号、执行者和状态，断线可读。测试模型不可取得确认工具、原表值和非受控表头。
- [ ] 确认凭据使用独立随机值和时限，仅绑定服务端预检快照，客户端不能提交事实、基版替换或声称已核验。校验编辑修订、目标、基版、原件摘要、映射与结果，拒绝过期、修改后重用、并发过时、错项目与取消。无可用事实不得发布空项目。用 SQLite 原子写入版本、来源、项目字典、回执和终态，失败回滚保留草稿。事务骨架如下，幂等键还须校验同一草稿与动作。

```sql
BEGIN IMMEDIATE;
-- 读取已有回执或核对活动草稿、单次凭据、原件及预检快照
-- 同事务追加不可变版本、更新项目头和回执
COMMIT;
```

- [ ] 已发布版本可列举、看差异与全部来源，可对旧版本重新预检恢复，独立确认后产生新版本，不覆盖旧事实。复用 S02 的 `Workbench(facts=...)` 或等价受限适配，按项目及不可变版本绑定 B1、B4、F1，实测 PCI 查询、原值核验、全部来源、历史与工作步骤可用。用只读 DuckDB 或本地关系查询处理业务数据，避免混用演示项目、同名项目或其他版本。保留 S02 只读应用的访问入口，前端可从回执直接进入所选资料查询。测试原件篡改后查数核验不能照常通过。
- [ ] 用临时 SQLite 与并发客户端验证上传后正式零变化、重复确认同一版本、取消/过期/错配无新增、服务重启后原回执、旧版可读、恢复、项目字典隔离、无模型运行及受控传输。运行 `tests/agent_s03`、`git diff --check`，只提交本任务文件 `feat(s03): bind reviewed imports to immutable versions and read-only queries`。

### Task 3 资料工作台与端到端交付

**Files** 仅新增 `app/agent_s03/index.html`、`app/agent_s03/workbench.js`、`app/agent_s03/workbench.css` 与必要的同目录资源，`tests/agent_s03/test_end_to_end.mjs` 和所需的同目录浏览器测试辅助。禁止修改旧版资产。

**Interfaces** 使用 `agent_s03.server.create_app(build_agent(state_dir, mode="offline"))`、`scripts/agent_s03/run_workbench.py --state-dir <临时目录> --mode offline --port <本机临时端口>`，入口 `/agent_s03/`。从 `/api/s03/bootstrap` 获取会话，以 `X-S03-Token` 访问服务端 Task 2 实际 API。项目、版本、凭据、成功状态和摘要均以服务端为准。消费上游 inventory、summary、issues、sources 的中文标签和状态。沿用 S01 的交互与 S02 的视觉和查询能力。

- [ ] 仿照 `tests/agent_s02` 浏览器启动方式，以 `S03_PYTHON` 指向已有 Python，先写真实 HTTP + Chromium 验收。用 `node --test tests/agent_s03/test_end_to_end.mjs` 看到初始页面或元素缺失的预期失败，再按场景逐步实现。对浏览器页面错误和未处理异常做断言。允许 `S03_SHOTS` 环境变量选择输出截图目录，禁将截图、浏览器配置、试验表和数据库提交。

```js
await page.goto(origin + "/agent_s03/")
await page.getByLabel("选择原始检测表").setInputFiles(files)
await page.getByRole("button", {name: "全量预检", exact: true}).click()
await page.getByRole("button", {name: "确认入库", exact: true}).waitFor()
```

- [ ] 用 frontend-design 的版式与可访问性原则做资料员工作台。首屏可直接新建/追加与多选原件，列出文件与工作表的采用情况、用途、年份、缺口、100 MiB 限制和进度。默认 Agent 分析，可只盘点。按步骤渐进展示，右栏按本轮真实事件回看，窄屏可开合。禁止以示例数或模型内部思考填充空白。长文件名和列名不撑破页面，焦点、键盘、读屏、横向表格滚动和对比度可用。
- [ ] 让用户看到原列、目标字段、单位、依据、影响行数和锁定，改映射、用建议、同结构批用、选表、排除、注明材质确认依据和采信冲突。显示预检新增、重复、待核、排除、冲突、有效覆盖和可比年份。每个问题能找到文件、表、原格与可操作修正。以 `textContent` 或安全等价方式显示原表文字。编辑后旧确认立即失效，慢响应不得覆盖新选择，明确部分入库的范围和限制。
- [ ] 确认前显示项目、基版、变化和留待核查项，显式“确认入库”和“取消导入”分开。重连可查回执，失败能修正草稿。回执可直接查对应版本实测与所有出处，回看历史及恢复经过另一次明确确认，提供可回到导入页的入口。遗漏字段、网络错误及取消均显示实际正式状态。
- [ ] 验收桌面和至少 390 px 窄屏，覆盖多文件与多表、人工决定、取消零入库、发布回执、刷新和来源查询、版本恢复；验证页面无整页横溢、信息可操作。运行浏览器专测及 `git diff --check`，只提交自有文件 `feat(s03): guide field review, explicit confirmation and traceable receipt`。
