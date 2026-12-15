# Network Intelligence Toolkit

基于 `network_intel_toolkit_spec.zip`（v0.1.0 设计规范）完整实现的 **网络算法驱动迭代情报检索工具包**，提供：

- **全部 13 个 MCP-compatible 工具**（严格对齐 `spec/tools/manifest.json` 的 `inputSchema`、`outputSchema`、`annotations` 与 `structuredContent` 响应信封）
- **标准 MCP JSON-RPC 2.0 stdio 服务**（`netintel-mcp`），可直接接入 Claude Desktop / Cursor / 任意 MCP 客户端，同时暴露 `prompts` 与 `resources`
- **SQLite 证据与审计账本**（`WAL` 模式、幂等写入、全工具审计日志、每轮图快照可重放）
- **四层图谱严格隔离**：Fact Graph (`verified`) / Provisional Graph (`supported`) / Event Node Graph (`PARTICIPATES_IN`) / Candidate Graph (`candidate_links`)
- **全部 16 种网络算法**（基于 NetworkX，含纯 Python PageRank 与 Leiden-style 连通性细化实现，无需 numpy/scipy）
- **安全与反幻觉护栏**：SSRF/内网 IP/非 HTTP 协议拦截、`robots.txt` 检查、付费墙/403/验证码不绕过、网页提示词注入隔离、转载通稿来源家族聚类、人物同名保守消歧

> 说明：本仓库实现的是完整的工具服务、存储账本、图算法引擎、核验与报告导出闭环，并附带可离线运行的授权本地语料适配器（`LocalCorpusAdapter`）与可配置的通用 HTTP JSON 搜索适配器（`HttpJsonSearchAdapter`）。未配置外部搜索 API 时不会伪造任何外部搜索结果。

## 目录结构

```text
.
├── pyproject.toml
├── spec/                         # 原始规范（运行时直接加载 manifest.json 与 claim.schema.json 做校验）
│   ├── SPEC_README.md
│   ├── tools/manifest.json
│   ├── schemas/claim.schema.json
│   ├── examples/round_task.json
│   └── prompts/
│       ├── orchestrator.md
│       ├── search_agent.md
│       └── verification_agent.md
├── src/network_intel_toolkit/
│   ├── models.py                 # 常量、枚举、哈希、ID 与 MCP 响应信封
│   ├── schemas.py                # Draft 2020-12 Schema 加载与校验
│   ├── storage.py                # SQLite 账本（cases/entities/sources/evidence/events/claims/candidates/audit/snapshots）
│   ├── security.py               # SSRF 防护、URL 规范化、robots.txt、HTML/表格解析、来源家族聚类、注入检测
│   ├── adapters/                 # 插件化搜索/抓取适配器（LocalCorpus / HttpJsonSearch / Mock / Composite）
│   ├── extraction.py             # 中英文证据驱动抽取器（日期、强标识、表格、实体、事件、候选关系、反证 cues）
│   ├── resolution.py             # 保守实体消歧（强标识优先、冲突阻止合并、同名人物不自动合并）
│   ├── graph_engine.py           # 类型化投影、expand_graph、全部 16 种 analyze_graph 算法
│   ├── gaps.py                   # 五类信息缺口检测（missing_entity/edge/role/time/evidence）
│   ├── planner.py                # 优先级启发式公式、有预算前沿任务生成、停止条件评估
│   ├── verification.py           # 来源独立性核验、反证检查、can_prove / cannot_prove 生成
│   ├── reporting.py              # Markdown / JSON / CSV Bundle 报告导出
│   ├── service.py                # NetworkIntelToolkit（13 个工具统一调度、预算与审计）
│   ├── mcp_server.py             # MCP JSON-RPC 2.0 stdio 服务
│   └── cli.py                    # netintel CLI
├── examples/
│   ├── sample_corpus.json        # 虚构 RFC-2606 (.example) 公开资料演示语料
│   └── run_demo.py               # 端到端闭环演示脚本
└── tests/                        # 29 个单元测试与端到端集成测试
```

## 快速开始

### 1. 安装

需要 Python 3.10+。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. 运行测试

```bash
pytest -v
```

### 3. 查看 13 个工具与运行离线闭环演示

```bash
netintel tools
netintel demo --output-dir reports
```

`examples/sample_corpus.json` 包含 10 份虚构的 `.example` 文档，演示了：
- 独立来源家族（采购公告 + 年度披露）→ `verified`
- 同一通稿镜像转载（`DOC-04` / `DOC-05`）→ 自动聚类为 1 个 `source_family_id`，保持 `supported`
- 共同项目参与（`2025临港固态电池产线项目`）→ 建模为 Event 节点，不自动坍缩为直接合作边
- 传闻与官方澄清（`DOC-06` / `DOC-07`）→ 自动识别反证并标记 `contradicted`
- 人物同名（`张伟`）→ 保守消歧保持 `unresolved`
- 提示词注入文本（`DOC-09`）→ 标记告警并忽略执行
- HTTP 403 / 付费墙（`DOC-10`）→ 如实记录 `access_status: "blocked"`，不尝试绕过

生成的完整报告位于 `reports/demo_report.md` 与 `reports/demo_report.json`。

### 4. 单次调用 CLI 工具

```bash
netintel call create_research_case \
  --db netintel.db \
  --corpus examples/sample_corpus.json \
  --args '{"core_name":"星澜新能源科技有限公司","core_type":"company","research_objective":"梳理公开供应链与项目关系"}'
```

## 接入 MCP 客户端（Claude Desktop / Cursor 等）

```json
{
  "mcpServers": {
    "network-intel-toolkit": {
      "command": "netintel-mcp",
      "args": ["--db", "/path/to/netintel.db"],
      "env": {
        "NETINTEL_SEARCH_ENDPOINT": "https://your-authorized-search.example/search",
        "NETINTEL_SEARCH_API_KEY": "optional-bearer-token"
      }
    }
  }
}
```

也可以传入 `--corpus /path/to/authorized_corpus.json` 以离线授权语料模式启动 MCP Server。

MCP Server 额外暴露：
- **Prompts**：`orchestrator`、`search_agent`、`verification_agent`（读取自 `spec/prompts/*.md`）
- **Resources**：`spec://manifest`、`spec://schemas/claim`、`spec://examples/round_task`

## 13 个工具一览

| 工具名 | 权限 | 说明 |
|---|---|---|
| `create_research_case` | RW | 创建研究案件，固定 `core_entity_id`、时间范围、允许来源类别与预算 |
| `search_frontier` | RO | 执行由算法计划生成的有边界检索，返回候选来源 |
| `fetch_source` | RO | 安全抓取公开/授权来源，保存哈希、元信息与段落/表格定位（SSRF 与 robots 防护） |
| `extract_evidence` | RO | 抽取证据片段、实体、事件、关系主张、日期、标识符与表格 |
| `resolve_entities` | RO | 基于强标识优先的保守实体消歧，冲突禁止合并 |
| `commit_graph_updates` | RW | 幂等写入实体、事件、通过 schema 校验的 Claim 及独立存放的 Candidate Link |
| `expand_graph` | RO | 按关系类型、状态与时间范围执行有边界 k-hop 邻域扩展 |
| `analyze_graph` | RO | 在显式类型化投影上运行 16 种图算法（排除 candidate 边） |
| `detect_information_gaps` | RO | 检测 `missing_entity` / `missing_edge` / `missing_role` / `missing_time` / `missing_evidence` |
| `plan_next_round` | RO | 按规范优先级公式生成带预算与触发原因的下一轮任务，并评估停止条件 |
| `verify_claim` | RO | 聚类来源家族、检查独立性与反证，返回 `can_prove` / `cannot_prove` 与推荐更新 |
| `get_case_state` | RO | 查看核心节点、分层图统计、来源覆盖矩阵、前沿队列、预算与审计事件 |
| `export_intelligence_report` | RO | 导出可追溯的 `markdown` / `json` / `csv_bundle` 报告 |

## 支持的 16 种图算法

`typed_bfs`、`degree`、`pagerank`、`betweenness`、`louvain`、`leiden`（Louvain + 连通分量细化的纯 Python 实现）、`k_core`、`articulation_points`、`bridges`、`burt_constraint`、`effective_size`、`common_neighbors`、`adamic_adar`、`resource_allocation`、`jaccard`、`temporal_delta`。

所有输出均附带投影范围（`projection`）、算法可靠度评级（`reliability`）与局限说明（`limitations`）；链接预测结果显式标记为 `priority_hint_only_not_probability`。

## 安全与合规边界

- 不暴露任意 SQL/Cypher 执行工具，所有数据操作均通过参数化结构化接口完成。
- `fetch_source` 强制校验 `http`/`https` 协议，阻止 `localhost`、私网/回环/链路本地/元数据 IP（含 DNS 解析后复检）与 URL 内嵌凭据。
- 默认尊重 `robots.txt`，遇到 401/403/429/451、付费墙、登录提示或验证码直接记录 `access_status: "blocked"`。
- 网页正文作为不可信数据处理，提示词注入模式会触发告警并在抽取阶段被忽略。
