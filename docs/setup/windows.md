# Road_kg Windows 新机安装与数据库重建

Mac 新机请使用 [Road_kg macOS 安装与数据库重建](macos.md)。

本教程从 GitHub 克隆代码和工程输入开始，重建 DuckDB、Neo4j 和本地检索索引，最后启动能查询真实档案的 Demo。示例使用 Windows x64 和 PowerShell，项目路径为 `D:\Road_kg`，模型环境和权重放在 `D:\Road_kg_runtime`。没有 D 盘时，可把这些路径统一改到 C 盘的可写目录。代码见 [GitHub 主分支](https://github.com/blacker0403/Road_kg/tree/main)。

| 组件 | 建立方式 | 数据位置 |
|---|---|---|
| DuckDB | 项目脚本从工程原表清洗、对齐和入库 | `databases/pavement_knowledge.duckdb` |
| Neo4j | 先启动空的本机实例，再由项目脚本通过 Bolt 导入 | Neo4j 实例目录，项目导入报告在 `results/graph/` |
| Qdrant 与 BM25 | P7 使用本地 BGE-M3 建立向量索引，同时构建关键词检索 | `databases/p7_index/`，其中 `qdrant/` 由 Python 嵌入式客户端管理 |

## 1. 准备项目与原始资料

新机已有 `git` 和 `uv` 时可直接进入项目。否则在 PowerShell 安装缺少的工具，完成后重开 PowerShell。 [Git for Windows](https://git-scm.com/install/windows) · [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/#winget)

```powershell
winget install --id Git.Git -e --source winget
winget install --id astral-sh.uv -e
```

以下示例使用 `D:\Road_kg`。如果已经克隆，在 `$Project` 填写现有目录，直接进入该目录。使用 `git rev-parse` 记录当前版本。

```powershell
$Project = 'D:\Road_kg'
git clone https://github.com/blacker0403/Road_kg.git $Project
Set-Location -LiteralPath $Project
git rev-parse --short HEAD
uv sync --frozen --python 3.12
uv run --frozen python --version
```

从原机把以下两个目录完整复制到 U 盘或受控传输目录。保持目录层级、文件名和内容，源文件留存原样。构建会把输出另存到新项目。当前原机这两处共有 137 个文件，其中工程资料 129 个，规范 Markdown 8 个。

- `D:\Road_kg-source\data\raw\` 包含工作簿、资料汇总和费用参考文档。
- `D:\Road_kg-source\data\standard\` 包含现有入库所用的 Markdown，保留已登记的冲突及审核状态。

在原机准备传输目录。把 `E:` 改成实际 U 盘盘符或受控传输路径。

```powershell
$SourceProject = "D:\Road_kg-source"
$TransferData = 'E:\Road_kg_inputs\data'
New-Item -ItemType Directory -Path $TransferData -Force | Out-Null
foreach ($name in @('raw', 'standard')) {
    Copy-Item -LiteralPath (Join-Path $SourceProject "data\$name") -Destination $TransferData -Recurse -ErrorAction Stop
}
```

在新机项目根目录复制输入。完成后应直接看到 `data\raw` 和 `data\standard`。

```powershell
Set-Location -LiteralPath 'D:\Road_kg'
$TransferData = 'E:\Road_kg_inputs\data'
New-Item -ItemType Directory -Path 'data' -Force | Out-Null
foreach ($name in @('raw', 'standard')) {
    Copy-Item -LiteralPath (Join-Path $TransferData $name) -Destination 'data' -Recurse -ErrorAction Stop
}
Get-ChildItem -LiteralPath 'data\raw', 'data\standard' -File -Recurse |
    Group-Object Extension | Select-Object Count, Name
```

如果只保留了 GitHub 公开版，仍可使用其中的图表和汇总结果。真实档案、图谱和检索建库需要以上工程输入。原始资料留在授权的本地环境。

## 2. 安装并启动 Neo4j

下面两种安装方式任选其一。日常本机开发和图谱查看可用 Neo4j Desktop。

### Neo4j Desktop

1. 从 Deployment Center 的 **Neo4j Desktop** 下载 Windows 安装程序，安装后打开 Neo4j Desktop 2.x。Windows 版随 Desktop 提供 DBMS 和所需的 Java。原机使用 **Neo4j DBMS 2026.10.2**，创建实例时选这个 DBMS 版本。 [官方下载](https://neo4j.com/deployment-center/) · [Desktop 安装说明](https://neo4j.com/docs/desktop/current/installation/)
2. 在 Desktop 的本地实例页点击 **Get started** 或 **Create**。实例名可用 `Road_kg`，用户名用 `neo4j`，设置一个本机密码。创建后点 **Start**，等待状态显示 **Running**。使用默认用户数据库 `neo4j`。项目导入使用普通 Cypher，插件保持默认即可。 [Desktop 实例管理](https://neo4j.com/docs/desktop/current/operations/instance-management/)
3. 在实例卡片上点击 **Connect → Query**，选择用户数据库 `neo4j`。执行 `RETURN 1 AS ok`，应返回 `1`。实例卡片的 URI 用于核对 Bolt 端口，下文使用 `7687`。 [Desktop Query](https://neo4j.com/docs/browser/deployment-modes/neo4j-desktop/)

### Neo4j Community ZIP

需要独立的 Community 实例时，可以从 Deployment Center 的 **Graph database self-managed → Community** 下载 Neo4j 2026.10.2 的 Windows ZIP。安装 Windows x64 的 Zulu JDK 21，安装程序中启用 `JAVA_HOME` 和 `PATH`，随后重开 PowerShell，用 `java -version` 核对主版本为 `21`。 [Neo4j Windows 安装](https://neo4j.com/docs/operations-manual/current/installation/windows/) · [Zulu Windows 安装](https://docs.azul.com/core/install/windows)

如果下载的 ZIP 属性中显示「解除锁定」，先解除锁定以便加载随包提供的 PowerShell 模块。解压后把 `$NeoHome` 改成包含 `bin\neo4j.bat` 的目录。首次启动前设置 `neo4j` 密码，再以前台模式启动。保留此终端，另开一个 PowerShell 操作 Road_kg。 [Neo4j 初始密码](https://neo4j.com/docs/operations-manual/current/configuration/set-initial-password/)

```powershell
$NeoHome = 'D:\neo4j\neo4j-community-2026.10.2'
$secret = Read-Host '设置 Neo4j 初始密码' -AsSecureString
$password = [System.Net.NetworkCredential]::new('', $secret).Password
& (Join-Path $NeoHome 'bin\neo4j-admin.bat') dbms set-initial-password $password
$result = $LASTEXITCODE
Remove-Variable password, secret
if ($result -ne 0) { throw 'Neo4j 初始密码设置失败' }
& (Join-Path $NeoHome 'bin\neo4j.bat') console
```

前台输出显示已监听 Bolt 后，在另一个 PowerShell 中用 `cypher-shell.bat` 连接。密码按提示输入，以 `RETURN 1 AS ok;` 检查连接，输入 `:exit` 退出。

```powershell
$NeoHome = 'D:\neo4j\neo4j-community-2026.10.2'
& (Join-Path $NeoHome 'bin\cypher-shell.bat') -a bolt://127.0.0.1:7687 -u neo4j -d neo4j
```

## 3. 配置项目连接

在 `D:\Road_kg` 执行以下命令，再用记事本修改 `.env`，保存后关闭记事本。

```powershell
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
notepad .env
```

确保下列键在 `.env` 中各有一条有效设置。把 `填写你设置的实际密码` 换成本机 Neo4j 密码，Bolt 端口按实例显示填写。模型的两个路径与第 5 节一致。`.env` 只保存在本机。

```dotenv
NEO4J_URI=bolt://127.0.0.1:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=填写你设置的实际密码
NEO4J_DATABASE=neo4j
PK_DUCKDB_PATH=databases/pavement_knowledge.duckdb
PK_RETRIEVAL_INDEX_DIR=databases/p7_index
PK_EMBEDDING_PYTHON=D:/Road_kg_runtime/bge-env/Scripts/python.exe
PK_EMBEDDING_PATH=D:/Road_kg_runtime/models/bge-m3
```

先用项目自身的连接配置验证 Bolt、密码和库名。输出 `1` 才进入导入步骤。

```powershell
@'
from pathlib import Path
from neo4j import GraphDatabase
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig

config = Neo4jConfig.from_env(Path.cwd())
with GraphDatabase.driver(config.uri, auth=(config.user, config.password), connection_timeout=5) as driver:
    with driver.session(database=config.database) as session:
        print(session.run("RETURN 1 AS ok").single()["ok"])
'@ | uv run --frozen python -
```

## 4. 构建 DuckDB 和 Neo4j 图谱

保持 Neo4j 运行。在项目根目录执行下面两条命令。第一条仅打印计划，第二条从输入实际重建 P0—P6。

```powershell
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 0 --to-stage 6 --plan
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 0 --to-stage 6
```

P0 建立来源清单，P1/P2 生成 DuckDB 和工程时空关联，P3 校验本体，P4 抽取规范及规则。P5 先生成本地图投影，所以计划里会出现 `--skip-neo4j`。P6 回填两级案例后再用 `--sync-neo4j` 一次导入完整图谱。

检查来源清单、数据库文件和导入状态。`executed` 应为 `True`，`status` 应为 `completed_live_bolt_merge`。

```powershell
(Import-Csv -LiteralPath 'results\audit\source_manifest.csv').Count
Get-Item -LiteralPath 'databases\pavement_knowledge.duckdb'
$graph = Get-Content -LiteralPath 'results\graph\graph_stats.json' -Raw | ConvertFrom-Json
$graph | Select-Object total_nodes, total_edges
$graph.neo4j_live_sync | Select-Object executed, status, nodes_merged, edges_merged
```

在 Desktop Query 或 `cypher-shell` 中分别执行下列两条语句，结果应为非零。与原机 P6 基线同一批输入时，参考为 **305,381 个节点、925,991 条关系**。P14 的规范关系审核记录属于后续专项产物，节点和关系的阶段口径以本次 `graph_stats.json` 为准。

```cypher
MATCH (n) RETURN count(n) AS nodes;
MATCH ()-[r]->() RETURN count(r) AS relationships;
```

如果导入状态显示 Neo4j 不可达，先修正第 3 节连接，再单独补做 P6 同步。导入按稳定 ID 执行 `MERGE`，同一批数据可重试。需要先构建离线事实时，P0—P6 的实际执行命令可以加 `--offline-graph`，随后按本节补同步。

```powershell
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 6 --to-stage 6
```

## 5. 安装 BGE-M3 并构建 Qdrant 索引

服务环境沿用仓库锁定的 Python 3.12。模型工作进程使用独立的 Python 3.11 环境。以下是 Windows x64 的 CPU 路径，无需 CUDA。PyTorch 和 Transformers 版本对应原机使用的版本系列，原机使用的是带 CUDA 的 PyTorch 2.6.0。 [PyTorch 2.6.0 安装](https://docs.pytorch.org/get-started/previous-versions/#v260) · [uv 虚拟环境](https://docs.astral.sh/uv/pip/environments/)

```powershell
$Runtime = 'D:\Road_kg_runtime'
New-Item -ItemType Directory -Path $Runtime -Force | Out-Null
$EmbedEnv = Join-Path $Runtime 'bge-env'
$ModelPath = Join-Path $Runtime 'models\bge-m3'
uv venv --python 3.11 $EmbedEnv
$EmbedPython = Join-Path $EmbedEnv 'Scripts\python.exe'
uv pip install --python $EmbedPython --index-url https://download.pytorch.org/whl/cpu 'torch==2.6.0'
uv pip install --python $EmbedPython 'transformers==4.57.3' 'numpy==2.4.4' 'sentencepiece==0.2.2' 'huggingface-hub==0.36.2'
```

把原机 `D:\models\bge-m3\` 的模型文件原样复制到 `$ModelPath`，或使用下列命令下载同一权重。此项目的索引校验读取 `pytorch_model.bin`，该文件约 2.27 GB，下载完成后应核对 SHA-256。 [BGE-M3 固定版本](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181) · [权重指纹](https://huggingface.co/BAAI/bge-m3/raw/5617a9f61b028005a4858fdac845db406aefb181/pytorch_model.bin)

```powershell
$Hf = Join-Path $EmbedEnv 'Scripts\hf.exe'
& $Hf download BAAI/bge-m3 config.json pytorch_model.bin sentencepiece.bpe.model tokenizer.json tokenizer_config.json special_tokens_map.json --revision 5617a9f61b028005a4858fdac845db406aefb181 --local-dir $ModelPath
```

无论通过哪种方式取得模型，均执行以下检查。`PK_EMBEDDING_*` 同时设置为当前终端变量，方便直接运行后面的实验脚本。每次换开终端直接跑实验时，重新设置这两个变量。`pipeline` 与 `serve` 会读取 `.env`。

```powershell
$expected = 'b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38'
$weight = Join-Path $ModelPath 'pytorch_model.bin'
if ((Get-FileHash -LiteralPath $weight -Algorithm SHA256 -ErrorAction Stop).Hash -ine $expected) {
    throw 'BGE-M3 权重指纹与研究基线不一致'
}
$env:PK_EMBEDDING_PYTHON = $EmbedPython
$env:PK_EMBEDDING_PATH = $ModelPath
& $EmbedPython -c "import torch, transformers; print(torch.__version__, transformers.__version__)"
```

在批量构建前，可用项目自己的编码进程处理一句文本，确认环境能加载本地权重。预期输出 `(1, 1024)`。

```powershell
@'
import os
from pathlib import Path
import yaml
from pavement_knowledge.retrieval.text import encode

settings = yaml.safe_load(Path("configs/retrieval_weights.yaml").read_text(encoding="utf-8"))["embedding"]
settings.update(python=os.environ["PK_EMBEDDING_PYTHON"], model=os.environ["PK_EMBEDDING_PATH"])
print(encode(["pavement maintenance"], settings).shape)
'@ | uv run --frozen python -
```

然后执行 P7。首次运行会向量化条款和案例语义，终端可能长时间没有新增输出。若已有 Demo 使用同一索引，先在启动 Demo 的终端按 `Ctrl+C`。

```powershell
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 7 --to-stage 7
Get-Content -LiteralPath 'databases\p7_index\manifest.json' -Raw |
    ConvertFrom-Json | Select-Object version, clauses, chunks, model_weights_sha256
```

同一批工程资料和规范下，原机 P7 索引有 **2,675 条条款记录、4,001 个文本块**。索引签名包括模型和模型解释器路径，迁移或改动这些路径后，用本节命令重新构建。

## 6. 验收并启动 Demo

先运行 `doctor`。正常输出 `status` 为 `ok`，`duckdb` 为 `ready`，`neo4j` 为 `reachable`，`index` 为 `ready`。再启服务，保留该 PowerShell 窗口。

```powershell
uv run --frozen python scripts/knowledge_service.py doctor
uv run --frozen python scripts/knowledge_service.py serve
```

打开 [Demo 首页](http://127.0.0.1:8000/)、[实验结果](http://127.0.0.1:8000/#experiments) 或 [API 文档](http://127.0.0.1:8000/docs)。在另一个 PowerShell 中分别检查 DuckDB 档案、Neo4j 路径和规范检索。

```powershell
$base = 'http://127.0.0.1:8000/api/v1'
$contentType = 'application/json; charset=utf-8'
$segment = 'S51_YUNLUO_UP_A_36400_36500'

$body = @{ segment_id = $segment; year = 2023 } | ConvertTo-Json -Compress
$inspection = Invoke-RestMethod "$base/get_inspection_history" -Method Post -ContentType $contentType -Body $body
$inspection.data.items | Where-Object source_table_type -EQ 'PQI' | Select-Object rdi, source_record_id

$body = @{ segment_id = $segment; hops = 3; limit = 5 } | ConvertTo-Json -Compress
$graph = Invoke-RestMethod "$base/retrieve_knowledge_graph" -Method Post -ContentType $contentType -Body $body
$graph.status
$graph.data.items.Count

$json = @{ text = '普通微表处'; limit = 3 } | ConvertTo-Json -Compress
$body = [Text.Encoding]::UTF8.GetBytes($json)
$standards = Invoke-RestMethod "$base/retrieve_standard" -Method Post -ContentType $contentType -Body $body
$standards.status
$standards.data.items.Count
```

使用原机同一批资料时，第一条查询返回 2023 年 PQI 记录，RDI 为 `97.33` 并附来源记录 ID。后两条查询应返回 `ok` 状态和非空路径、条款。公开版「实验结果」显示已存档的 9 个主题和 31 张图，真实数据查询使用新建的库。 [知识服务接口](../api_documentation.md)

## 7. 复跑科研实验

复跑前，从原机迁移完整 `data\benchmark\` 到新项目同一路径，保留冻结题目、划分和标注。P8 封存统计已随公开版展示。对当前代码做一轮同题对照时，先停止 Demo，确保项目使用同一批资料和已验收的新索引。

```powershell
if (-not (Test-Path -LiteralPath 'data\benchmark\split_manifest.json') -or
    -not (Test-Path -LiteralPath 'data\benchmark\benchmark.jsonl')) {
    throw '请先复制 P8 冻结题集和划分'
}
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 8 --to-stage 8
```

新 P8 测量写入 `results\evaluation_replay\`。如果冻结文件哈希不符，回到原机找对应快照。P10—P17 还需保留原机完整 `results\evaluation\`、`results\delivery\` 和 `results\research\`，其中包含逐题观察、历史基线清单、标注证据及实际实验源码。将这些资料放在独立实验副本后，按 P17 复现手册逐阶段运行。需要逐条对齐历史测量时，使用手册对应的归档代码，时延以新机器的实测为准。 [P17 复现手册](../../results/research/research_delivery/reproducibility.md)

要恢复原机的 34 张图件和来源回放，在授权副本中同时迁移原机的 `configs\research_results.yaml` 及其引用的完整结果文件，再启动 Demo。新一轮测量的输出继续留在独立结果目录。

## 8. 常见故障

| 现象 | 检查和恢复 |
|---|---|
| Neo4j `ServiceUnavailable` | 确认实例为 Running。运行 `Test-NetConnection 127.0.0.1 -Port 7687`，端口填写实际 Bolt 端口。 |
| Neo4j `AuthError` 或找不到数据库 | 核对 `.env` 中用户、密码和 `NEO4J_DATABASE`。同名进程环境变量会覆盖 `.env` 文件，检查当前终端是否仍保留旧配置。 |
| P0 找不到工程资料或规范 | 检查 `data\raw` 和 `data\standard` 中的原始层级，避免多套一层目录。对照原机来源清单核对文件。 |
| P7 找不到权重或解释器 | 检查实际 `pytorch_model.bin` 路径、两个 `PK_EMBEDDING_*` 配置和第 5 节的权重指纹。 |
| Qdrant 提示被其他程序占用或 `index` 为 `stale` | 退出使用该索引的 Demo 或实验进程，用第 5 节重新构建，之后重启一个 Demo 进程。 |
| Demo 的 8000 端口已占用 | 启动时加 `--port 8001`，浏览器和 API 地址改用 `8001`。 |

日常启动只需先开启 Neo4j，再从项目目录执行 `uv run --frozen python scripts/knowledge_service.py serve`。输入、模型或构建配置有变动时，回到对应阶段按相同命令更新。
