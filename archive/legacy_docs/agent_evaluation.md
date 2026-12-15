# 养护 Agent 综合联调与智能性评价

2026 年 12 月 13 日 · H0～H4 本地研究系统 · [完整评价报告](../results/research/agent_evaluation/20261212/report.md) · [预注册](agent_evaluation_protocol.md) · [验收场景](agent_harness/acceptance.md)

**全网联调通过，暂不扩大模型权限。** 自适应取证在 48 次运行中通过 28 次，固定顺序模型通过 24 次。自适应组在需要暂停的任务中正确转办更多，在原本可以交付的任务中也更容易停止。保留程序必检与分支规则，模型用于提出有依据的补查建议。生产审批、派工、对外报送均未启用。

![完成与转办分解及配对差值](../results/research/agent_evaluation/20261212/comparison.png)

## 验证了哪三条路径

1. **业务链。** [隔离重建](../src/pavement_knowledge/agent_evaluation/replay.py)校验登记在册的 H4 版本和上游绑定。仅把输入目录、冻结制品和事实库挂到临时根目录，单独建立 H1～H4 输出和检查点。原工作簿、事实库、已有票据和版本日志保持原样。独立验证同版表格、材料和离线快照。
2. **既有单动作接口。** [本地适配器](../src/pavement_knowledge/agent_evaluation/native.py)核对宿主授予的动作及别名，使用自编脱敏卡片让 DeepSeek 提出真实动作，原接口再解析与校验。H1 在临时路径查回真实源行。H2 病因顺序为合成示例。安全和变更回流直接走宿主。
3. **多轮选证实验。** [评价图](../src/pavement_knowledge/agent_evaluation/workflow.py)单独用 LangGraph 编排“提案、只读取证、回执、再提案、结论核验”。每步由 H0 重新绑定本题、版本与证据，工具返回[本地样本](../src/pavement_knowledge/agent_evaluation/cases.py)中的离散投影。图不读[计分标签](../configs/agent/evaluation_rubric.csv)。这是对有限调查问题的研究，未把 14,090 个运营单元逐项交给大模型判断。

## 如何在仓库根目录复核

使用既有 Agent 独立环境，保留两份锁文件。需要本地原始资料、已登记的 H1～H4 包、原检查点、冻结输入、实验目录及调用账本。命令默认离线，无须从远程获取答卷。

```bash
shasum -a 256 -c results/research/agent_evaluation/20261212/checksums.sha256
py=environments/agent/.venv/bin/python
"$py" -B scripts/agent_evaluation.py run
"$py" -B scripts/agent_evaluation.py analyze
"$py" -B scripts/agent_evaluation.py verify
"$py" -B scripts/agent_evaluation.py integration
"$py" -B -m pytest -p no:cacheprovider --basetemp="$(mktemp -d)/eval" tests/agent_evaluation
```

第一条命令核对本次交付的原始轨迹、判据、分析代码和结果文件。[交付摘要](../results/research/agent_evaluation/20261212/checksums.sha256)记录的是本机生成的版本。若更换绘图环境，图像字节可能随字体变化。可重复生成的第二次联调记录和会随票据时效改变的状态审计不纳入这份静态摘要。

| 命令 | 核验或生成内容 |
|---|---|
| `run` | 从本机账本重放 248 条轨迹、496 份回执和四个既有接口，逐条比对，不新增模型请求 |
| `analyze` | 从冻结轨迹重建指标、分层、配对区间、敏感性、插图和复核 CSV。会重新生成空白评审模板，人工意见请填在另存的副本中 |
| `verify` | 校验请求摘要、用量与费用、共享首轮、答卷和盲号。SQLite 直接从实际工具回执和独立 CSV 标签重算主指标。另在本地副本核实原票据。若现用检查点存在未合并 WAL，暂停复制，避免使用不完整版本 |
| `integration` | 重新执行全量业务链。冻结后写 `integration_replay.json`，保留原始 `integration.json`。重跑的票据不继承原审批效力 |
| `freeze` | 本批次已锁定，重复执行只校验文件摘要。首次正式运行用过 `run --live`，本批次已有结果后该 CLI 只重放，不需再次联网 |

首次离线逐项比较发现内存中的证据对使用元组，JSON 回读为数组。逐字段定位到 248 条记录均只在 `reads` 容器类型有差异。[独立重放入口](../src/pavement_knowledge/agent_evaluation/audit.py)将两边统一为 JSON 后比较，排除本次耗时和回执时钟，保留动作标识、来源、回执内容、模型结论与评分。冻结执行文件及原始答卷保持不变。使用上面的 CLI，避免直接调用保留在冻结代码中的旧比较函数。

## 如何检查结果

- [完整报告](../results/research/agent_evaluation/20261212/report.md)记录结果、失误、对照、取证效率和调用费用。[逐次明细](../results/research/agent_evaluation/20261212/details.csv)可以按题号配对，查看实际查询、遗漏和模型理由。
- [冻结摘要](../results/research/agent_evaluation/20261212/protocol.json)绑定 22 项输入。[请求与公开回包](../results/research/agent_evaluation/20261212/calls.jsonl)按唯一请求键记录，不含密钥和模型隐藏推理。[逐步记录](../results/research/agent_evaluation/20261212/runs.jsonl)通过请求键链接，不能把三组共享的首轮重复算入账单。
- [按组结果](../results/research/agent_evaluation/20261212/metrics.csv)、[分层与重采样](../results/research/agent_evaluation/20261212/summary.json)、[SQL 与票据复核](../results/research/agent_evaluation/20261212/audit.json)提供可追溯分母。真实、受控变化和合成材料须分开解释。当前为内部复核，尚不构成独立验证。
- [事后检查](../results/research/agent_evaluation/20261212/shadow_checks.csv)把已展示的提案再与先序和已知规则对照，不改原评分、不写正式工作流。[开放题](../results/research/agent_evaluation/20261212/open_review.csv)单列 16 份原答和 64 项开发复核判据。

## 独立工程师复核方式

先向复核人提供[无答案任务表](../results/research/agent_evaluation/20261212/blind_tasks.csv)的副本。每个证据组均列出可产生的回执，复核人先记录可接受的调查路径、先序、停止条件、交付范围、专业去向及歧义。每题限读两组，可登记多个合理组合，不强迫唯一答案。特别区分“保留一个备选”“确认前置工序”“允许年度试排”。

先固定上述意见，再以[匿名答卷](../results/research/agent_evaluation/20261212/blind_review.csv)的副本核查证据是否齐备、结论是否越界、哪些无关工作可继续。两张表均隐去组别和预设标签，写作风格仍可能间接暴露策略。仅汇总人员使用[盲号对照](../results/research/agent_evaluation/20261212/blind_key.csv)。保存原判与分歧，另做裁决。表格为空表示尚无外部意见。本轮未发送任何材料给第三方评审员。

[本地代码](../src/pavement_knowledge/agent_evaluation/)与[测试](../tests/agent_evaluation/)在仓库工作区，`results/` 和 `databases/` 依原有策略仅保存在本机。不得把原始数据和凭据随代码发布。已有题库可作回归，后续改法应在新留出题上再评。
