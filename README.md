# Network Intelligence Toolkit

![Version](https://img.shields.io/badge/version-0.2.0-176b87)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![MCP](https://img.shields.io/badge/MCP-13%20tools-553c9a)

**网络算法驱动的迭代式公开情报检索与图谱核验工具包**（基于 `spec/` 中的 v0.1.0 设计规范并演进至 **v0.2.0**）：

- **全部 13 个 MCP-compatible 工具**（严格对齐 `spec/tools/manifest.json` 的 `inputSchema`、`outputSchema`、`annotations` 与 `structuredContent` 响应信封，100% 向后兼容）
- **标准 MCP JSON-RPC 2.0 stdio 服务**（`netintel-mcp`），可直接接入 Claude Desktop / Cursor / 任意 MCP 客户端，同时暴露 `prompts` 与 `resources`
- **SQLite 证据与审计账本**（`WAL` 模式、幂等写入、全工具审计日志、每轮快照可重放、旧版 DB 自动幂等迁移）
- **四层图谱严格隔离**：Fact Graph (`verified`) / Provisional Graph (`supported`) / Event Node Graph (`PARTICIPATES_IN`) / Candidate Graph (`candidate_links`)
- **30 种语义谓词 + 16 种纯 Python 网络算法**：无需 numpy/scipy，覆盖股权、控制、家族、基金 GP/LP、中介审计、商业/借贷、竞争对标、诉讼与弱线索；提供统一 `results_normalized`（`scores` + `top_k`）与 `top_nodes()`
- **v0.2.0 实战提效能力**：`fork_case` 跨轮零重映射分叉、`diff_cases` 增量与中心性跃迁对比、`merge_entities` 事务级实体合并、`detect_conflicts` 数值/口径冲突自动检测、`lint_graph` 一键体检、`executive_brief` 与 **8 章自包含 HTML 报告（`dossier_html`）**
- **安全与反幻觉护栏**：SSRF/内网 IP/非 HTTP 协议拦截、`robots.txt` 检查、付费墙/403/验证码不绕过、网页提示词注入隔离、转载通稿与正文“来源：”署名聚类、人物同名保守消歧

```mermaid
flowchart LR
    A[create_research_case] --> B[search_frontier / fetch_source]
    B --> C[extract_evidence / resolve_entities]
    C --> D[commit_graph_updates<br/>SQLite 4层图谱]
    D --> E[analyze_graph<br/>16种算法 + results_normalized]
    E --> F[detect_information_gaps / plan_next_round]
    F -->|fork_case 零重映射| B
    D --> G[verify_claim / detect_conflicts / lint_graph]
    G --> H[export_intelligence_report<br/>MD / JSON / CSV / executive_brief / 8章HTML]
```

> 说明：本仓库实现的是完整的工具服务、存储账本、图算法引擎、核验与报告导出闭环，并附带可离线运行的授权本地语料适配器（`LocalCorpusAdapter`）与可配置的通用 HTTP JSON 搜索适配器（`HttpJsonSearchAdapter`）。未配置外部搜索 API 时不会伪造任何外部搜索结果。

## 30 秒快速开始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 运行全量测试
pytest -v

# 查看 13 个 MCP 工具 & 跑离线端到端闭环演示
netintel tools
netintel demo --output-dir reports
```

`examples/sample_corpus.json` 包含 10 份虚构的 `.example` 文档，演示了独立来源核验、通稿镜像聚类、共同项目 Event 建模、传闻反证标记、同名人物保守消歧、提示词注入告警与 HTTP 403 阻断。

## v0.2.0 生命周期与交付 CLI

```bash
# 一键图谱体检（孤立分量、模糊重名、标识符碰撞、悬空引用、数值冲突）
netintel lint-graph --db case.db --case CASE-XXXX

# 跨轮增量分叉（保留全部旧 ID，无需手工 remap）
netintel fork --db case.db --case CASE-XXXX --note "round 8"

# 对比两轮案件（新增实体/来源/状态迁移/Betweenness 跃迁）
netintel diff --db case.db --old CASE-OLD --new CASE-NEW

# 事务级合并重复实体（自动迁移 claim/gap/candidate，移除自环）
netintel merge-entities --db case.db --case CASE-NEW --keep ENT-KEEP --drop ENT-DUP1 ENT-DUP2 --short-name "标准简称"

# 导出执行摘要（Markdown）或自包含 8 章交互式 HTML 报告（含内联 SVG 拓扑图）
netintel export-preset --db case.db --case CASE-NEW --preset dossier_html --out reports/dossier.html
netintel export-preset --db case.db --case CASE-NEW --preset executive_brief --out reports/brief.md
```

## 目录结构

```text
.
├── LICENSE                       # MIT License
├── pyproject.toml                # v0.2.0 包配置
├── spec/                         # 原始规范（manifest.json 与 claim.schema.json 运行时校验）
├── src/network_intel_toolkit/
│   ├── models.py                 # 30 个语义谓词、PREDICATE_GROUPS、SOURCE_CLAIM_TYPES、信封
│   ├── schemas.py                # Draft 2020-12 Schema 加载与校验
│   ├── storage.py                # SQLite 账本 + v0.1→v0.2 幂等迁移
│   ├── security.py               # SSRF/robots、URL 规范化、标题+正文定位、转载署名聚类
│   ├── adapters/                 # 插件化搜索/抓取适配器
│   ├── extraction.py             # 中英文证据驱动抽取器
│   ├── resolution.py             # 保守实体消歧
│   ├── graph_engine.py           # 16 种图算法 + results_normalized + top_nodes()
│   ├── ops.py                    # v0.2.0：fork/diff/merge_entities/detect_conflicts/lint_graph
│   ├── gaps.py                   # 五类信息缺口检测
│   ├── planner.py                # 有预算前沿规划与停止条件评估
│   ├── verification.py           # 来源独立性核验、转载署名检测、数值口径保留
│   ├── reporting.py              # Markdown / JSON / CSV / executive_brief / 8章 HTML 导出
│   ├── service.py                # NetworkIntelToolkit（13 个 MCP 工具 + v0.2.0 Python API）
│   ├── mcp_server.py             # MCP JSON-RPC 2.0 stdio 服务
│   └── cli.py                    # netintel CLI
├── examples/                     # 离线演示语料与运行脚本
└── tests/                        # 单元测试与端到端集成测试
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

所有输出均附带投影范围（`projection`）、算法可靠度评级（`reliability`）、局限说明（`limitations`）以及统一格式 `results_normalized`；链接预测结果显式标记为 `priority_hint_only_not_probability`。

## 安全与合规边界

- 不暴露任意 SQL/Cypher 执行工具，所有数据操作均通过参数化结构化接口完成。
- `fetch_source` 强制校验 `http`/`https` 协议，阻止 `localhost`、私网/回环/链路本地/元数据 IP（含 DNS 解析后复检）与 URL 内嵌凭据。
- 默认尊重 `robots.txt`，遇到 401/403/429/451、付费墙、登录提示或验证码直接记录 `access_status: "blocked"`。
- 网页正文作为不可信数据处理，提示词注入模式会触发告警并在抽取阶段被忽略。
- `dossier_html` 模板对全部外部标题、摘要、链接与标签执行 `html.escape` 防 XSS 转义。
