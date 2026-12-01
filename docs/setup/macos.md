# Road_kg macOS 安装与数据库重建

在已装 Homebrew 的 Mac 上，从工程原始资料重建 DuckDB、Neo4j 图谱和 Qdrant 检索索引，再启动本地 Demo。命令适用于 macOS 默认的 zsh。项目示例放在 `~/Projects/Road_kg`，模型放在 `~/road-kg-runtime`。已经克隆到其他位置时，下面的 `PROJECT` 改成实际路径。 [GitHub 主分支](https://github.com/blacker0403/Road_kg/tree/main)

| 组件 | 建立方式 | 验收位置 |
| --- | --- | --- |
| DuckDB | P0—P4 从工作簿和规范构建档案、条款与规则 | `databases/pavement_knowledge.duckdb` |
| Neo4j | Homebrew 安装空实例，P6 回填案例后通过 Bolt 导入 | `results/graph/graph_stats.json` 和 Cypher 实际计数 |
| Qdrant 与 BM25 | P7 使用本地 BGE-M3 和规范语料建立检索 | `databases/p7_index/manifest.json`。Qdrant 由项目内嵌运行 |

## 1. 安装工具并进入项目

先查系统版本和芯片。`arm64` 对应 Apple 芯片的原生终端，`x86_64` 对应 Intel 运行环境。Apple 芯片如果在 Rosetta 终端里显示 `x86_64`，请用原生终端和原生 Homebrew 执行本教程。第 5 节按芯片安装不同来源的 PyTorch。

```sh
sw_vers -productVersion
uname -m
brew --prefix
brew update
brew install uv neo4j
brew list --versions uv neo4j openjdk@21 cypher-shell
```

此时项目所需 Python 可以由 `uv` 管理。Homebrew 的 `neo4j` 公式同时安装 OpenJDK 21 和 Cypher Shell，当前提供与原机相同的 DBMS 版本 `2026.10.2`，版本号可用上面的命令核对。 [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/#homebrew) · [Neo4j 的 Homebrew 公式元数据](https://formulae.brew.sh/api/formula/neo4j.json)

若 Mac 上缺 `git`，先运行 `brew install git`。已经克隆时设置 `PROJECT` 为实际目录，跳过 `mkdir` 和 `git clone`。`git rev-parse` 用于记录当前版本。

```sh
export PROJECT="$HOME/Projects/Road_kg"
mkdir -p "$(dirname "$PROJECT")"
git clone https://github.com/blacker0403/Road_kg.git "$PROJECT"
cd "$PROJECT"
git rev-parse --short HEAD
uv sync --frozen --python 3.12
uv run --frozen python --version
```

## 2. 迁移原始资料

从原电脑把 `data/raw/` 和 `data/standard/` 完整复制到 U 盘或其他授权传输目录。保持文件名和目录层级。原机的同批资料有 129 个工程输入和 8 个规范 Markdown。保留规范的原有内容与审核口径，构建产物另存到 Mac 的项目目录。 [原机打包命令](windows.md#1-准备项目与原始资料)

在 Mac 的 Finder 中查看 U 盘卷名，把下面的 `TRANSFER` 改为实际 `data` 目录。例如卷名为 `TRANSFER` 时路径如下。源目录和目标目录都保留末尾的 `/`，以便复制目录内容。`rsync` 跳过 macOS 元数据文件。

```sh
cd "$PROJECT"
ls /Volumes
export TRANSFER='/Volumes/TRANSFER/Road_kg_inputs/data'
mkdir -p data/raw data/standard
rsync -rt --exclude='.DS_Store' --exclude='._*' "$TRANSFER/raw/" data/raw/
rsync -rt --exclude='.DS_Store' --exclude='._*' "$TRANSFER/standard/" data/standard/
find data/raw data/standard -type f ! -name '.DS_Store' ! -name '._*' | wc -l
```

用原机同一批资料，新机文件计数应为 `137`。研究复跑还需要原机 `data/benchmark/` 中的冻结题集。只查看公开图表时，可用第 6 节的 `serve` 命令直接启动。

## 3. 启动 Neo4j 并配置连接

仅在全新实例第一次启动前设置 `neo4j` 用户密码。密码至少 8 个字符，后面配置 `.env` 时要使用同一个密码。已初始化的实例使用既有密码，直接从 `brew services start neo4j` 开始。 [Neo4j 初始密码](https://neo4j.com/docs/operations-manual/current/configuration/set-initial-password/) · [Neo4j macOS 安装](https://neo4j.com/docs/operations-manual/current/installation/osx/)

```sh
printf '请输入 Neo4j 初始密码：'
IFS= read -rs roadkg_password
printf '\n'
neo4j-admin dbms set-initial-password "$roadkg_password"
unset roadkg_password
```

确认设置成功后启动服务。`brew services start` 会启动实例并在当前用户登录时自动启动。DBMS 和项目 API 分别使用 Bolt `7687` 和 HTTP `8000`。 [Homebrew 的 Neo4j 服务配置](https://formulae.brew.sh/formula/neo4j)

```sh
brew services start neo4j
brew services list
cypher-shell -a bolt://127.0.0.1:7687 -u neo4j -d neo4j
```

Cypher Shell 会要求输入密码。新实例使用用户数据库 `neo4j`，以下语句应返回 `1` 和实际 DBMS 版本。输入 `:exit` 回到 zsh。

```cypher
RETURN 1 AS ok;
CALL dbms.components() YIELD name, versions, edition RETURN name, versions[0] AS version, edition;
```

在项目目录创建 `.env`。打印出来的两条 `PK_EMBEDDING_*` 已展开为这台 Mac 的绝对路径，可直接复制到文件里。已有 `.env` 时保留其他设置，编辑下面列出的键。`nano` 里用 `Ctrl+O` 保存、回车确认，`Ctrl+X` 退出。

```sh
cd "$PROJECT"
export RUNTIME="$HOME/road-kg-runtime"
export EMBED_ENV="$RUNTIME/bge-env"
export MODEL_DIR="$RUNTIME/models/bge-m3"
mkdir -p "$RUNTIME"
test -f .env || cp .env.example .env
printf 'PK_EMBEDDING_PYTHON=%s\nPK_EMBEDDING_PATH=%s\n' "$EMBED_ENV/bin/python" "$MODEL_DIR"
nano .env
```

核对 `.env` 中的 Neo4j 设置与下面一致，将密码换成实际值，再填入上一条命令打印的两个路径。配置中的路径需要实际绝对路径，服务读取 `.env` 时按字面值使用。DuckDB 和 Qdrant 使用项目的默认相对路径。 [项目服务配置](../api_documentation.md)

```dotenv
NEO4J_URI=bolt://127.0.0.1:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=填写你的实际密码
NEO4J_DATABASE=neo4j
PK_DUCKDB_PATH=databases/pavement_knowledge.duckdb
PK_RETRIEVAL_INDEX_DIR=databases/p7_index
```

用项目自身的 `.env` 读取方式验证连接。输出 `1` 后继续建库。

```sh
uv run --frozen python - <<'PY'
from pathlib import Path
from neo4j import GraphDatabase
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig

cfg = Neo4jConfig.from_env(Path.cwd())
with GraphDatabase.driver(cfg.uri, auth=(cfg.user, cfg.password), connection_timeout=5) as driver:
    with driver.session(database=cfg.database) as session:
        print(session.run("RETURN 1 AS ok").single()["ok"])
PY
```

## 4. 从原表重建 DuckDB 与 Neo4j 图谱

保持 Neo4j 运行，在项目根目录先看计划，再执行构建。P0—P4 审计、清洗、对齐和抽取规范规则。P5 先构建本地图投影，计划中的 `--skip-neo4j` 是预期行为。P6 生成两级案例后，用 `--sync-neo4j` 导入完整图谱。

```sh
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 0 --to-stage 6 --plan
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 0 --to-stage 6
```

构建完检查 DuckDB 文件和图谱导入报告。`status` 应为 `completed_live_bolt_merge`，`executed` 应为 `true`。同一批输入的原机 P6 参考规模为 **305,381 个节点、925,991 条关系**。以本次导入报告和实际图计数为准。

```sh
ls -lh databases/pavement_knowledge.duckdb
uv run --frozen python - <<'PY'
import json
from pathlib import Path

graph = json.loads(Path("results/graph/graph_stats.json").read_text(encoding="utf-8"))
sync = graph["neo4j_live_sync"]
print(f"Nodes: {graph['total_nodes']}, relationships: {graph['total_edges']}")
print(json.dumps(sync, ensure_ascii=False, indent=2))
assert sync["executed"] and sync["status"] == "completed_live_bolt_merge"
PY
```

再次打开 Cypher Shell，分别执行下面两条查询确认库里实际有节点和关系。若报告显示 Neo4j 不可达，修复第 3 节连接后执行 `uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 6 --to-stage 6` 补导入。同批记录按稳定 ID 执行 `MERGE`，修复连接后可重试。

```cypher
MATCH (n) RETURN count(n) AS nodes;
MATCH ()-[r]->() RETURN count(r) AS relationships;
```

## 5. 安装 BGE-M3 并建立本地检索索引

模型进程使用独立的 Python 3.11 环境。根据第 1 节的 `uname -m` 结果选择下面一组命令。当前项目在 Mac 上使用 CPU 做向量编码。

### Apple 芯片 arm64

```sh
uv venv --python 3.11 --seed "$EMBED_ENV"
"$EMBED_ENV/bin/python" -m pip install 'torch==2.6.0'
```

PyTorch 2.6.0 提供 Python 3.11 的 macOS arm64 wheel。 [PyTorch 发布文件](https://pypi.org/project/torch/2.6.0/#files)

### Intel 芯片 x86_64

Intel 版的 PyTorch 2.6.0 从 conda-forge 安装。它包含适用于 Python 3.11 的 CPU 构建。 [conda-forge 的 PyTorch 2.6.0 构建记录](https://api.anaconda.org/release/conda-forge/pytorch/2.6.0) · [Micromamba 用法](https://mamba.readthedocs.io/en/latest/user_guide/micromamba.html)

```sh
brew install micromamba
export MAMBA_ROOT_PREFIX="$RUNTIME/mamba"
micromamba create -y -p "$EMBED_ENV" --override-channels -c conda-forge \
  'python=3.11' 'pytorch=2.6.0=cpu_generic_py311_*' pip
```

### 两种 Mac 共用的模型步骤

```sh
"$EMBED_ENV/bin/python" -m pip install \
  'transformers==4.57.3' 'numpy==2.4.4' 'sentencepiece==0.2.2' 'huggingface-hub==0.36.2'
"$EMBED_ENV/bin/python" -c 'import torch, transformers; print(torch.__version__, transformers.__version__)'
```

可以把原机 `D:\models\bge-m3\` 的文件复制到 `$MODEL_DIR`，或运行以下命令下载同一版本。权重文件 `pytorch_model.bin` 约 2.27 GB，Qdrant 索引会保存其指纹。 [BGE-M3 固定版本](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181) · [权重 SHA-256](https://huggingface.co/BAAI/bge-m3/raw/5617a9f61b028005a4858fdac845db406aefb181/pytorch_model.bin)

```sh
"$EMBED_ENV/bin/hf" download BAAI/bge-m3 \
  config.json pytorch_model.bin sentencepiece.bpe.model tokenizer.json tokenizer_config.json special_tokens_map.json \
  --revision 5617a9f61b028005a4858fdac845db406aefb181 --local-dir "$MODEL_DIR"
```

校验模型应返回 `OK`。再用项目的实际编码进程做单句检查，应输出 `(1, 1024)`。下面两个 `export` 也用于在当前终端直接运行实验脚本。另开终端直接跑实验时重设这两项。`pipeline` 和 `serve` 会读取第 3 节保存的 `.env`。

```sh
printf '%s  %s\n' b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38 \
  "$MODEL_DIR/pytorch_model.bin" | shasum -a 256 -c -
export PK_EMBEDDING_PYTHON="$EMBED_ENV/bin/python"
export PK_EMBEDDING_PATH="$MODEL_DIR"
uv run --frozen python - <<'PY'
import os
from pathlib import Path
import yaml
from pavement_knowledge.retrieval.text import encode

settings = yaml.safe_load(Path("configs/retrieval_weights.yaml").read_text(encoding="utf-8"))["embedding"]
settings.update(python=os.environ["PK_EMBEDDING_PYTHON"], model=os.environ["PK_EMBEDDING_PATH"])
vectors = encode(["pavement maintenance"], settings)
assert vectors.shape == (1, 1024)
print(vectors.shape)
PY
```

第一次建立索引会批量编码规范条款和案例语义。若 Demo 已打开，在其终端按 `Ctrl+C` 释放嵌入式 Qdrant。完成后应生成索引清单，同批资料的原机 P7 参考规模为 2,675 条条款记录和 4,001 个文本块。

```sh
uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 7 --to-stage 7
uv run --frozen python -m json.tool databases/p7_index/manifest.json
```

## 6. 验收并启动 Demo

`doctor` 应返回 `status=ok`、`duckdb=ready`、`neo4j=reachable`、`index=ready`。启动服务后保持终端运行。

```sh
uv run --frozen python scripts/knowledge_service.py doctor
uv run --frozen python scripts/knowledge_service.py serve
```

在另一个终端运行下列命令，查看服务健康检查、同批资料的 RDI 和 Neo4j 路径。第一行使用第 1 节选择的项目目录。规范请求会测试 Qdrant 和模型。对应原机资料，档案查询返回的 RDI 为 `97.33`，路径和条款应有结果。 [项目接口说明](../api_documentation.md#真实调用示例)

```sh
cd "$HOME/Projects/Road_kg"
curl -fsS http://127.0.0.1:8000/api/v1/health | uv run --frozen python -m json.tool
uv run --frozen python - <<'PY'
import json
from urllib.request import Request, urlopen

def query(operation, body):
    request = Request(
        f"http://127.0.0.1:8000/api/v1/{operation}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urlopen(request, timeout=120) as response:
        result = json.load(response)
    assert result["status"] == "ok", result["status"]
    return result["data"]["items"]

segment = "S51_YUNLUO_UP_A_36400_36500"
rows = query("get_inspection_history", {"segment_id": segment, "year": 2023})
rdi = next(row["rdi"] for row in rows if row["source_table_type"] == "PQI")
paths = query("retrieve_knowledge_graph", {"segment_id": segment, "hops": 3, "limit": 5})
clauses = query("retrieve_standard", {"text": "普通微表处", "limit": 3})
assert rdi == 97.33 and paths and clauses
print(f"RDI: {rdi}, graph paths: {len(paths)}, standard clauses: {len(clauses)}")
PY
open 'http://127.0.0.1:8000/#experiments'
```

可以从 [Demo 首页](http://127.0.0.1:8000/) 查询真实资料。公开版的 [实验结果](http://127.0.0.1:8000/#experiments) 显示 9 个研究主题与 31 张存档图。要恢复原机 34 张图和来源回放，同时迁移原机的 `configs/research_results.yaml` 和它引用的完整结果文件。

## 7. 复跑科研实验

复跑前停止 Demo，将原机的 `data/benchmark/` 复制到项目同一路径，保留原题、开发与测试划分和独立标注。P8 的新测量写到 `results/evaluation_replay/`。提前检查冻结文件，避免流水线在缺少划分时创建新题集。

```sh
if [ -f data/benchmark/split_manifest.json ] && [ -f data/benchmark/benchmark.jsonl ]; then
  uv run --frozen python scripts/knowledge_service.py pipeline --from-stage 8 --to-stage 8
else
  printf '%s\n' '请先复制冻结题集和划分。'
fi
```

重画科研图时可安装项目会识别的中文字体 `brew install --cask font-noto-sans-cjk-sc`。P10—P17 还需原机完整的 `results/evaluation/`、`results/delivery/` 和 `results/research/`。其中包含封存观察、阶段清单和实验代码。按 P17 手册在独立副本复跑各阶段，耗时以 Mac 的实测为准。 [中文字体](https://formulae.brew.sh/cask/font-noto-sans-cjk-sc) · [P17 复现手册](../../results/research/research_delivery/reproducibility.md)

## 8. 日常启动与排查

平时先用 `brew services start neo4j` 确认图数据库运行，再在项目目录执行 `uv run --frozen python scripts/knowledge_service.py serve`。服务端口冲突时，可在 `serve` 后加 `--port 8001`。需要停止 Neo4j 时运行 `brew services stop neo4j`。

| 现象 | 检查和恢复 |
| --- | --- |
| Neo4j 启动失败或 Bolt 连不上 | 查看 `brew services list`，并用 `tail -n 60 "$(brew --prefix)/var/log/neo4j.log"` 查看启动日志。用 `lsof -nP -iTCP:7687 -sTCP:LISTEN` 核对占用端口的实例。 |
| Bolt 认证失败或找不到库 | 用 `cypher-shell` 复测用户和密码，再核对本地 `.env` 的用户库 `neo4j`。同名终端环境变量优先于 `.env`。 |
| `uv` 找不到 PyTorch 2.6 的 Mac wheel | 用 `uname -m` 核对终端架构。Apple 芯片使用 `arm64` 原生终端，Intel 按第 5 节走 conda-forge。 |
| 模型找不到或索引显示 `stale` | 核对 `.env` 中模型和解释器的绝对路径，重新验证权重指纹，再跑 P7。 |
| Qdrant 提示目录被占用 | 退出持有同一索引的 Demo 或实验进程，再执行构建或启动。 |
| 新生成的科研图中文显示方框 | 安装第 7 节的 Noto Sans CJK SC，再启动一个新的 Python 进程绘图。 |
