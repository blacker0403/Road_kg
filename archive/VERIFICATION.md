# 2026-12-15 论文主线精简验证

## 九项复审整改

本节为本轮验收结果。下方保留[初次迁移记录](#初次迁移记录)，其中 381 项测试、160 个现行文件、681 条历史校验记录及原版 `config.py` 保护范围均以当时工作区为准。

| 复审项 | 验证内容与结果 |
|---|---|
| 1 · 回放发布保护 | A、B、C、D、独立 PCI 建模及 V4 验收共六个入口，缺少输出目录、写入受保护目录、通过别名指向发布目录均在计算前拒绝。B 用模拟计算验证双构建输出，PCI 写入临时清单并逐字典比对原 11 条 `stage2_code_sha256`。Stage 1 不声明已重做 Stage 2。 |
| 2 · Agent V4 报告 | 缺少 `--out`、指向发布目录或 `evaluation/`、嵌套符号链接和硬链接均拒绝。独立副本重建成功，保存的逐轮结果及时间戳不变。 |
| 3 · 本地工作台 | 分别模拟 H1、H2 缺失，均明确报错。真实输入保留 14,090 单元及 147 个安全复核标记。外部三路线测试继续禁止读取本地运营资料。 |
| 4 · 历史校验 | 复核六份清单的 751 条记录，新增 30 条升级结果及 40 条原 Agent 评测记录。模拟归档脚本摘要改变，校验失败。 |
| 5 · Phase E | 临时目录映射全部原产物，原清单通过。分别清空 `code_sha256`、`inputs_sha256` 后均因指定目录的清单摘要不匹配而被拒绝。 |
| 6 · D 的审计快照 | 当前配置摘要通过，旧摘要作为用户 `--before` 输入被拒绝。已登记的历史快照按原件校验通过。 |
| 7 · 同进程复核 | 首次检查完整 830 项，接着分别修改临时映射和临时主线清单，均检测出异常。恢复副本后再次通过。 |
| 8 · 主线配置 | 移除 P0–P9 加载器，验证项目定位、文件环境和环境变量优先级。仅显式执行 B0/B1 的子进程加载旧版配置，208 行除耗时外逐项一致。 |
| 9 · 延迟读配置 | 新进程拒绝打开 `prior_screening.yaml` 时，可以导入 OPS、两个 API 与盲评模块。实例化历史筛查器时才要求该文件。原配置下复查 6 种工法、32 个字段及 22 行 VoI。 |

### 定向与全量测试

两次 pytest 均使用指定参数。各次测试间移出上一轮的临时目录，保留独立日志。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-rework" --tb=short -W error::FutureWarning tests/prediction_v3_2/test_release_guards.py tests/agent_v4/test_wave4_evaluation.py tests/agent_v4/test_runtime_config.py tests/research_v3_ui/test_migrated_inputs.py tests/research_v3_ui/test_research_v3_ui.py::test_external_network_all_endpoints_without_local_road_data tests/thesis_evaluation_v3/test_release_integrity.py
```

```text
....................................                                     [100%]
36 passed in 18.75s
```

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim-rework" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4
```

```text
........................................................................ [ 18%]
........................................................................ [ 36%]
........................................................................ [ 54%]
........................................................................ [ 72%]
........................................................................ [ 90%]
........................................                                 [100%]
400 passed in 122.20s (0:02:02)
```

### 发布校验、静态导入和进程内接口

全量测试结束后再次运行，输出与测试期间的独立复核一致。AST 和 TestClient 沿用下方初次迁移记录中的检查片段。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

```json
{
  "phase": "E",
  "mainline": {
    "active": 165,
    "diagnostic": 160,
    "agent_v4": 28,
    "client_checksums": 751,
    "drift": []
  },
  "checked": 365,
  "sizes": {
    "inputs_sha256": 323,
    "code_sha256": 16,
    "outputs_sha256": 26
  },
  "drift": [],
  "sha256": "675fdc1b204cae96cd27f2178d5187eedc33cfb4935530b4702fefc174258d9a",
  "upstream": {
    "knowledge_v4_1": 229,
    "prediction_v3_1": 268,
    "decision_v3": 451,
    "ui_audit_v3": 24
  },
  "f0": {
    "results/research/four_module_evaluation/freeze.json": 135,
    "results/research/four_module_evaluation_v2/stage2_manifest.json": 25,
    "results/research/four_module_evaluation/assessment_code_manifest.json": 12,
    "data/prediction/panel_manifest_v1.json": 3,
    "results/research/performance_prediction/pred_s1_validation/manifest.json": 21,
    "results/research/performance_prediction/pred_s2_neural/manifest.json": 23,
    "results/research/performance_prediction/pred_s3_locked_test/manifest.json": 69,
    "results/research/performance_prediction/pred_s4_delivery/manifest.json": 256,
    "results/research/performance_prediction/markov_5yr_planning/manifest.json": 286
  },
  "unexposed": 74
}
```

```text
src: 93 Python files, 0 archived imports
scripts: 16 Python files, 0 archived imports
tests: 22 Python files, 0 archived imports
AST archived imports: 0
```

```text
GET /api/v3_research/health 200 application/json
GET /api/v3_research/network_meta 200 application/json
GET /research_v2/ 200 text/html
GET /api/v4/health 200 application/json
GET /agent_v4/ 200 text/html
Network connections: 0. Archive opens: 0.
```

### 输出隔离

下列为七个实际入口的 15 次命令行检查。首列是预期退出码 2，后接标准错误最后一行。A–D 及独立 PCI 每次应提供一个新的或空的独立根目录，生成的研究文件位于该根目录下的 `results/research/`，预测数据位于其 `data/`。Agent 报告重建则需提供含 `evaluation/`、`ablation/`、`optimization_audit/` 的独立副本。

```text
2 run_knowledge_v4_1_pipeline.py: error: the following arguments are required: --out/--out-dir
2 run_knowledge_v4_1_pipeline.py: error: argument --out/--out-dir: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/knowledge_v4_1
2 run_pred_v3_1_experiments.py: error: the following arguments are required: --out/--out-dir
2 run_pred_v3_1_experiments.py: error: argument --out/--out-dir: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/prediction_v3_1
2 run_decision_v3_pipeline.py: error: the following arguments are required: --out/--out-dir
2 run_decision_v3_pipeline.py: error: argument --out/--out-dir: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/decision_v3
2 audit_research_v3_ui.py: error: the following arguments are required: --out/--out-dir
2 audit_research_v3_ui.py: error: argument --out/--out-dir: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/ui_audit_v3
2 run_pred_v3_2_experiments.py: error: the following arguments are required: --out/--out-dir
2 run_pred_v3_2_experiments.py: error: argument --out/--out-dir: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/prediction_v3_2
2 run_v4_acceptance.py: error: the following arguments are required: --out/--out-dir
2 run_v4_acceptance.py: error: argument --out/--out-dir: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/prediction_v3_2/v4_acceptance
2 run_agent_v4_evaluation.py: error: --rebuild-report requires --out <staging_dir> with a copy of the results
2 run_agent_v4_evaluation.py: error: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/agent_v4
2 run_agent_v4_evaluation.py: error: Cannot stage inside a protected project directory: /Users/hut/project/Road_kg/results/research/agent_v4/evaluation
```

另在独立目录实际运行 PCI 的八个离线验收案例。原始冻结模型和账本均保持原状。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -W error::FutureWarning scripts/prediction_v3_2/run_v4_acceptance.py --out /private/tmp/roadkg-slim-rework-audit/pci-acceptance
```

```text
                         case_id  verification_ok                   tool_names  claim_count  llm_calls
      case1_guangyun_natural_5yr             True      query_archived_forecast           25          0
    case2_guangyun_novachip_2027             True predict_pavement_performance           25          0
    case3_guangyun_history_jumps             True      query_engineering_facts           14          0
    case4_yunluo_suspected_patch             True      query_engineering_facts            6          0
           case5_no_record_found             True      query_engineering_facts            7          0
         case6_conflict_evidence             True      query_engineering_facts            4          0
         case7_pci_fallback_unit             True      query_archived_forecast           25          0
case8_external_project_isolation             True       forecast|forecast_v3_2            0          0
```

### 数据路径与摘要探测

```text
Local units: 14090 safety_recheck: 147
```

```text
Current snapshot drift: []
Old digest supplied as current: rejected
Historical snapshot drift: []
Missing or unregistered local H1 input: /Users/hut/project/Road_kg/data/operational_inputs/h1/units.jsonl
Missing or unregistered local H2 input: /Users/hut/project/Road_kg/data/operational_inputs/h2/assessments.jsonl
```

```text
Unmodified requested release: 365 drift: []
Rejected inputs_sha256 ={} with all original outputs present
Rejected code_sha256 ={} with all original outputs present
```

```text
First pass True 830
Rejected edited copy: Archive relocation map changed
Rejected edited copy: Mainline inventory seal changed
Restored copy: all_intact=True
archive/legacy_results/research/agent_client_evaluation/20261213/checksums.sha256 561 drift: []
archive/legacy_results/research/agent_client_evaluation/20261213_v2/checksums.sha256 34 drift: []
archive/legacy_results/research/agent_client_evaluation/20261213_v2_1/checksums.sha256 40 drift: []
archive/legacy_results/research/agent_client_evaluation/20261213_v2_2/checksums.sha256 46 drift: []
archive/legacy_results/research/agent_client_upgrade/20261213/checksums.sha256 30 drift: []
archive/legacy_results/research/agent_evaluation/20261212/checksums.sha256 40 drift: []
Historical entries: 751
```

```text
test_only_active_settings_are_loaded passed
test_api_imports_without_prior_screening_config passed
test_report_requires_independent_output_before_any_writes passed
test_report_only_rebuild_keeps_all_live_records_and_metrics passed
Prior treatments 6 observed fields 32 VoI rows 22
```

```text
B0/B1 isolated offline replay: 208 records match except latency. Parent config unchanged. Network connections: 0.
```

```text
B2 V4-T001 rows 1 completed 1
B3 V4-T001 rows 1 completed 1
Network connections: 0. Archive opens: 0.
```

### 封存与归档对账

现行文件从 160 个增至 165 个，新增共享输出保护模块和四个测试文件。对照[复审前清单](mainline_sha256_before_review.json)，原 98 项摘要全部保留，新增两份历史校验清单、原版 `config.py` 和复审前清单。主线清单及持有其固定摘要的 `core/manifests.py` 延续原有独立信任边界。历史原件定位及恢复见[归档清单](ARCHIVE_MANIFEST.md#迁移前版本副本)。

```text
pre_slim: 58 files, 974741 bytes, drift: []
Previous artifact pins preserved: 98 True
Original config.py matches Pred-S4 and Markov: True
Old lock: 557d0bb6da55c17068eef11a4678daf103ffb18cf4d3d228a95bf80015cc245b
New lock: 1fe8dc2fa7fcb9d349de84168967a209a98ceb407fbb3c1cac0b27ffe4b5e9d2
```

复核 233 项移动和本轮前后 428 个文件的文件名、字节、修改时间、inode、SHA-256。197 个研究结果文件包括七个现行发布和 Phase E 的 8 个盲评文件，62 个 Agent V4 工作区文件包括两份独立账本。虚拟环境另外核对修改时间。本轮未重训、未重建全套科研产物、未发出外部模型请求。

```text
moves: 233 files: 2982 bytes: 1407745199 drift: []
```

```text
data/raw 130 drift: []
data/standard 10 drift: []
data/prediction_v2 5 drift: []
data/prediction_v3_1 2 drift: []
data/prediction_v3_2 8 drift: []
data/operational_inputs 7 drift: []
databases/pavement_knowledge.duckdb 1 drift: []
databases/agent_v4 62 drift: []
results/research 197 drift: []
uv.lock 1 drift: []
environments/agent/uv.lock 1 drift: []
.env 1 drift: []
src/pavement_knowledge/__init__.py 1 drift: []
archive/relocations.json 1 drift: []
archive/FILE_INVENTORY.tsv 1 drift: []
Files: 428
```

```text
.venv entries with newer mtime: 0
.venv-embedding entries with newer mtime: 0
environments entries with newer mtime: 0
```

## 初次迁移记录

在 `/Users/hut/project/Road_kg` 执行。所有 Python 进程使用 Agent 环境、`-B` 和 `PYTHONDONTWRITEBYTECODE=1`。下列命令与检查片段保留本次运行的标准输出。没有执行在线评测、外部模型请求、重训、双构建或盲评评分。

[迁移前后逐目录对照](ARCHIVE_MANIFEST.md#目录对照) · [完整移动映射](ARCHIVE_MANIFEST.md#完整移动映射) · [逐文件摘要](FILE_INVENTORY.tsv) · [反序列化引用表](pickle_references.txt)

## 1. 迁移和文件保护

迁移前 `lsof -nP +D "$PWD/databases"` 退出码为 1，标准输出与标准错误均为空。对每个原路径执行 `/bin/mv -n`。记录中的 `lsof 1` 为脚本打印的退出码。项目子项数含隐藏文件。

```text
lsof 1  
verified moves: 233 files: 2982 bytes: 1407745199
src/pavement_knowledge 35 -> 10 unexpected: set() missing: set()
scripts 31 -> 8 unexpected: set() missing: set()
tests 56 -> 7 unexpected: set() missing: set()
configs 23 -> 7 unexpected: set() missing: set()
app 13 -> 2 unexpected: set() missing: set()
results 13 -> 1 unexpected: set() missing: set()
results/research 47 -> 7 unexpected: set() missing: set()
databases 11 -> 2 unexpected: set() missing: set()
data 10 -> 7 unexpected: set() missing: set()
ontology 11 -> 3 unexpected: set() missing: set()
ontology/rules 9 -> 2 unexpected: set() missing: set()
docs 33 -> 5 unexpected: set() missing: set()
```

完成回放与测试后，再次核对每个移动项的原路径已腾空，目标子树的文件名、字节数、修改时间、inode 及 SHA-256 与迁移前一致。受保护工作区使用相同方法。216 个文件含两个保持不变的包入口文件。时间比较以纳秒为单位，比较结果中的 `[]` 为空差异列表。下方列出两份账本、事实库和两份锁文件的字节数与 SHA-256。`.env` 仅报告是否一致。

```text
moves: 233 files: 2982 bytes: 1407745199 drift: []
```

```text
data/raw 130 unchanged []
data/standard 10 unchanged []
databases/pavement_knowledge.duckdb 1 unchanged []
databases/agent_v4 62 unchanged []
results/research/thesis_evaluation_v3/blind_pack 8 unchanged []
uv.lock 1 unchanged []
environments/agent/uv.lock 1 unchanged []
.env 1 unchanged []
src/pavement_knowledge/__init__.py 1 unchanged []
src/pavement_knowledge/config.py 1 unchanged []
```

```text
databases/agent_v4/llm_usage_v4.sqlite3 28672 456805f2cd16a180ca2f1f198056946bcf0cf4cd39e3ef3fbc6e3057c97b6e1f unchanged
databases/agent_v4/interactive_llm_usage_v4.sqlite3 16384 174ce086efdc3859d894b08ea8ef3c11e299261ce9cb988d075d1d7dac0ea0b0 unchanged
databases/pavement_knowledge.duckdb 124006400 8c1da9faa8f313dca2059fe98ec7b13d2741a0cac5b9996664bcc8b4be3f23a5 unchanged
uv.lock 389839 d37737a8cbc451d1ce50f4c46b37e7f80b44d9dc39183c6f8232389703aa3f84 unchanged
environments/agent/uv.lock 879248 8f00df4ce5066f721f87b664ee8c25f60124039d754254aa159c22f9aa135c3b unchanged
Protected files: 216 drift: []
Active tree unchanged since move: True
```

另以迁移前目录快照的时间为界，使用 `find` 对环境目录进行修改时间检查。这里没有对整个虚拟环境做前后哈希比较。

```text
.venv entries with newer mtime: 0
.venv-embedding entries with newer mtime: 0
environments entries with newer mtime: 0
```

## 2. 冻结模型及预测一致性

迁移前对 `data/`、`results/`、`databases/` 下全部 5 个 pickle 用 `pickletools.genops` 遍历，记录指令偏移并还原栈和 memo 中的模块名与类名。共 118 条 `STACK_GLOBAL`，0 条 `GLOBAL`。主线只读取 `databases/agent_v4/models/forecast_bundle_2024.pkl`，其 22 个引用中只有偏移 15266 的 `pavement_knowledge.prediction_v2.models_v2.Features` 属于旧包。另四个模型仅供历史复现，详见[完整引用表](pickle_references.txt)。

[ForecastUnpickler](../src/pavement_knowledge/core/forecast_primitives.py) 对这个精确的模块名和类名做映射。主线通过 [load_frozen_bundle](../src/pavement_knowledge/agent_v4/model_bundle.py) 读取原文件，不注入旧模块。用原样模型对 14,090 个运营单元检验 PCI 中位数、区间下限和上限。

```text
configs/prediction_v3_1/forecast_primitives.yaml True
archive/legacy_configs/prediction/markov_5yr_v1.yaml True
archive/legacy_results/research/performance_prediction/pred_s4_delivery/segment_trajectories_2020_2025.parquet True
databases/pavement_knowledge.duckdb True
data/prediction_v2/asphalt_panel_v2.parquet True
data/prediction_v2/p6_registry.parquet True
data/prediction_v2/operational_features_2025.parquet True
data/prediction_v3_1/operational_2025_v3_1.parquet True
frozen_features=pavement_knowledge.core.forecast_primitives.Features, count=99, cutoff=2024, native_roundtrip=True
legacy modules []
verify_parity {'units': 14090, 'max_abs_diff': {'pci_standard_q50': 0.0, 'pci_standard_conformal_lo': 0.0, 'pci_standard_conformal_hi': 0.0}}
```

主线对象在内存重序列化后可用标准 `pickle.load` 读取。原始文件仍带旧类路径，直接对原字节调用标准 `pickle.load` 的验证在单独进程中临时恢复原包与配置后进行，五份均成功。未改写磁盘上的模型。

```text
ForecastUnpickler databases/agent_v4/models/forecast_bundle_2024.pkl ForecastBundle pavement_knowledge.core.forecast_primitives
pickle.load remapped in-memory round trip OK
pickle.load (isolated restore) databases/agent_v4/models/forecast_bundle_2024.pkl ForecastBundle
pickle.load (isolated restore) archive/legacy_results/research/performance_prediction/pred_s4_delivery/runtime_models_2023.pkl dict
pickle.load (isolated restore) archive/legacy_results/research/performance_prediction/pred_s4_delivery/runtime_models_2024.pkl dict
pickle.load (isolated restore) archive/legacy_results/research/prediction_v2/runtime_v2_bundle_2024.pkl dict
pickle.load (isolated restore) archive/legacy_results/research/prediction_v3/runtime_v3_bundle_2025.pkl dict
```

## 3. 静态导入

对 25 个旧包和迁移的脚本，检查 126 个文件的 `Import` 及 `ImportFrom` 节点，解析相对导入，并检查直接导入归档的情况。AST 结果仅覆盖静态导入。第 7 节另测显式请求和默认路径下的动态行为。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B - <<'PY'
import ast
import importlib.util
from pathlib import Path
import json
moves=json.loads(Path('archive/relocations.json').read_text())
legacy={Path(path).name for path in moves if path.startswith('src/pavement_knowledge/') and '__pycache__' not in path}
scripts={Path(path).stem for path in moves if path.startswith('scripts/')}
assert len(legacy)==25
errors=[]
for folder in ('src','scripts','tests'):
    files=sorted(Path(folder).rglob('*.py'))
    count=0
    for path in files:
        package='.'.join(path.parent.parts[int(folder=='src'):])
        for n in ast.walk(ast.parse(path.read_text(),filename=str(path))):
            if isinstance(n,ast.Import):
                modules=[x.name for x in n.names]
            elif isinstance(n,ast.ImportFrom):
                base=importlib.util.resolve_name('.'*n.level+(n.module or ''),package)
                modules=[base+'.'+alias.name for alias in n.names]
            else:continue
            for m in modules:
                parts=m.split('.')
                if (parts[0]=='archive' or parts[0] in legacy or len(parts)>1 and (
                    parts[0]=='pavement_knowledge' and parts[1] in legacy or parts[0]=='scripts' and parts[1] in scripts)):
                    errors.append((str(path),n.lineno,m))
                    count+=1
    print(f'{folder}: {len(files)} Python files, {count} archived imports')
print(f'AST archived imports: {len(errors)}')
assert not errors,errors
PY
```

```text
src: 92 Python files, 0 archived imports
scripts: 16 Python files, 0 archived imports
tests: 18 Python files, 0 archived imports
AST archived imports: 0
```

## 4. 七包联合回归

首轮为 `8 failed, 372 passed in 109.36s (0:01:49)`。外部路网隔离测试将共享的规范条款与本地路网输入一起拦截。修正后单独阻断 H1、H2、历史候选池和整个归档，允许共享规范条款，第二轮为 `380 passed in 118.05s (0:01:58)`。最后增加一项测试，模拟现行配置损坏，确认旧版副本无法掩盖漂移。最终没有失败、错误或 FutureWarning。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp="/private/tmp/roadkg-slim" --tb=short -W error::FutureWarning tests/knowledge_v4_1 tests/prediction_v3_1 tests/prediction_v3_2 tests/decision_v3 tests/research_v3_ui tests/thesis_evaluation_v3 tests/agent_v4
```

```text
........................................................................ [ 18%]
........................................................................ [ 37%]
........................................................................ [ 56%]
........................................................................ [ 75%]
........................................................................ [ 94%]
.....................                                                    [100%]
381 passed in 112.98s (0:01:52)
```

## 5. 进程内接口检查

使用 FastAPI TestClient。禁止网络连接与打开归档文件，Agent V4 使用离线模式和临时项目、会话与账本。未跟随重定向。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src environments/agent/.venv/bin/python -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi.testclient import TestClient
import sys
root=Path.cwd()
def offline(event,args):
    if event=='socket.connect':
        raise AssertionError('Network request during local smoke check')
    if event=='open' and isinstance(args[0],(str,bytes)):
        path=Path(args[0]) if isinstance(args[0],str) else Path(args[0].decode())
        if path.absolute().is_relative_to(root/'archive'):
            raise AssertionError(f'Archive read during smoke check: {path}')
sys.addaudithook(offline)
from pavement_knowledge.research_v3_ui.api import create_research_v3_app
from pavement_knowledge.agent_v4.server import create_agent_v4_app
with TemporaryDirectory(dir='/private/tmp',prefix='roadkg-smoke-') as tmp:
    t=Path(tmp)
    with TestClient(create_research_v3_app()) as research, TestClient(create_agent_v4_app(
            db_dir=t/'db',projects_root=t/'projects',ledger_path=t/'ledger.sqlite3',mode='offline')) as agent:
        for cli,paths in ((research,('/api/v3_research/health','/api/v3_research/network_meta','/research_v2/')),
                          (agent,('/api/v4/health','/agent_v4/'))):
            for path in paths:
                resp=cli.get(path,follow_redirects=False)
                print('GET',path,resp.status_code,resp.headers['content-type'].split(';')[0],flush=True)
                assert resp.status_code==200
                if path.endswith('/'):assert '<html' in resp.text.lower()
                else:assert resp.json()
                if path=='/api/v3_research/health':assert resp.json()['unit_count']==14090
print('Network connections: 0. Archive opens: 0.')
PY
```

```text
GET /api/v3_research/health 200 application/json
GET /api/v3_research/network_meta 200 application/json
GET /research_v2/ 200 text/html
GET /api/v4/health 200 application/json
GET /agent_v4/ 200 text/html
Network connections: 0. Archive opens: 0.
```

## 6. CLI 和发布校验

两条命令都在未设置 `PYTHONPATH` 的环境中直接执行，退出码均为 0。

```sh
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/agent_v4/cli_chat.py --help
```

```text
usage: cli_chat.py [-h] [--project PROJECT] [--onboard ONBOARD] [--yes]
                   [--session SESSION] [--prompt PROMPT] [--export-report DIR]

道路养护 Agent V4（DeepSeek AI 模式）。

options:
  -h, --help           show this help message and exit
  --project PROJECT    empty、road_kg_default 或外部项目编号
  --onboard ONBOARD    本地 CSV、XLSX 或 Parquet
  --yes                确认无歧义的默认映射
  --session SESSION    新建或继续指定会话
  --prompt PROMPT      单轮提问，省略后进入交互模式
  --export-report DIR  导出活动方案及六张台账
```

```sh
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-only
```

```json
{
  "phase": "E",
  "mainline": {
    "active": 160,
    "diagnostic": 160,
    "agent_v4": 28,
    "client_checksums": 681,
    "drift": []
  },
  "checked": 365,
  "sizes": {
    "inputs_sha256": 323,
    "code_sha256": 16,
    "outputs_sha256": 26
  },
  "drift": [],
  "sha256": "675fdc1b204cae96cd27f2178d5187eedc33cfb4935530b4702fefc174258d9a",
  "upstream": {
    "knowledge_v4_1": 229,
    "prediction_v3_1": 268,
    "decision_v3": 451,
    "ui_audit_v3": 24
  },
  "f0": {
    "results/research/four_module_evaluation/freeze.json": 135,
    "results/research/four_module_evaluation_v2/stage2_manifest.json": 25,
    "results/research/four_module_evaluation/assessment_code_manifest.json": 12,
    "data/prediction/panel_manifest_v1.json": 3,
    "results/research/performance_prediction/pred_s1_validation/manifest.json": 21,
    "results/research/performance_prediction/pred_s2_neural/manifest.json": 23,
    "results/research/performance_prediction/pred_s3_locked_test/manifest.json": 69,
    "results/research/performance_prediction/pred_s4_delivery/manifest.json": 256,
    "results/research/performance_prediction/markov_5yr_planning/manifest.json": 286
  },
  "unexposed": 74
}
```

现行清单用 [mainline_sha256.json](../configs/thesis_evaluation_v3/mainline_sha256.json) 校验源码、脚本、测试、配置、前端与运行输入。清单自身由 [manifests.py](../src/pavement_knowledge/core/manifests.py) 中的固定摘要校验，这两个文件不计入 160 个现行文件。历史发布按原摘要验证。旧的逻辑路径由前缀映射或登记过的迁移前版本解析，原 F0 九份清单合计 830 项。各组校验范围有重叠，不能相加解释为独立文件总量。

## 7. 附加回放

**Phase A**　保留原始候选与图边，重算贪心和图打包，比较 351 行的每一个字段和整个 CSV。未登记的输入被拒绝。[候选池范围](../data/operational_inputs/README.md)为 96 道回归题和 21 道未暴露题。新增问题或改变召回条件需要重新提取候选。

```text
audit True 0 37
Prior treatments 6
Unknown request rejected: Request outside the frozen PCST replay
Phase A graph ablation replay 351 rows, differing cells 0 [] external calls 0
SHA-256 0ccf9d9a48de90b86be56017e7f0dd42f0878ee0e047bb90669055dd22fb827b 0ccf9d9a48de90b86be56017e7f0dd42f0878ee0e047bb90669055dd22fb827b
```

**Phase F**　只有 `--offline-full --with-legacy-baselines` 会在隔离子进程中执行 B0/B1。下方包括参数说明、一次独立的双臂离线试跑、208 行历史回放和报告重建。

```sh
PYTHONDONTWRITEBYTECODE=1 environments/agent/.venv/bin/python -B scripts/agent_v4/run_agent_v4_evaluation.py --help
```

```text
usage: run_agent_v4_evaluation.py [-h] [--offline-full]
                                  [--with-legacy-baselines] [--live-llm]
                                  [--live-limit LIVE_LIMIT] [--out OUT]
                                  [--rebuild-report]

F8. Only an explicit live batch can write the evaluation ledger.

options:
  -h, --help            show this help message and exit
  --offline-full        Run all offline tasks on B2/B3
  --with-legacy-baselines
                        Also run archived B0/B1 native reads with --offline-
                        full
  --live-llm
  --live-limit LIVE_LIMIT
                        Cumulative F8 reservations (1–240)
  --out OUT             Directory for an isolated offline run or report
  --rebuild-report
```

默认的 B2/B3 各实际执行一题，禁止网络连接和打开归档文件。

```text
B2 V4-T001 rows 1 completed 1
B3 V4-T001 rows 1 completed 1
Network connections: 0. Archive opens: 0.
```

显式复算 B0/B1 的 208 行只排除耗时字段，其余字段逐行一致。在临时副本中用已发布记录分别重建四组、两组报告。下方报告检查里的 `B2 completed` 和 `B3 completed` 使用已记录的答卷，没有重新执行整批问答。

```text
Package path: ['/Users/hut/project/Road_kg/src/pavement_knowledge']
Legacy modules in parent: []
Appendix D tables 10
B0/B1 rows 208 native 30 completed 24 matching except latency
Legacy modules in parent: []
Report arms ['B0', 'B1', 'B2', 'B3'] charts 4
Legacy modules in parent: []
B2 completed
B3 completed
Report arms ['B2', 'B3'] charts 4
Legacy modules in parent: []
```

## 8. 复现范围

完整校验与历史消融需要本地归档，两个工作台的上述五个入口可独立打开。旧的报告和封存清单沿用发布时的路径。当前代码、配置和输入位置已有变化，Phase E 的双构建发布器会拒绝用不同的发布覆盖原目录。需复现原发布时，请在隔离副本按[恢复说明](ARCHIVE_MANIFEST.md#定位与恢复)操作。
