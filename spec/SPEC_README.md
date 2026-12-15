# Network Intelligence Toolkit（网络算法驱动的迭代情报检索工具包）

版本：0.1.0（工具包设计规范）  
目标：通过 Agent 调用工具，以固定核心节点为起点，依靠网络算法逐轮选择外围节点、关系和信息缺口，执行有证据支撑的公开信息检索。

> 本包是平台无关的 MCP-compatible 工具接口与工作流规范，不是已连接搜索供应商、数据库和图数据库的现成运行服务。要在 Agent 平台中真正调用，需要按本规范实现 MCP Server / function tools，并配置经授权的数据源连接器。

## 1. 产品目标

系统不是“多 Agent 各自搜一遍再汇总”，而是一个闭环：

`固定核心节点 → 当前图谱 → 网络算法 → 搜索前沿 → Agent 检索 → 原文证据 → 实体/关系解析 → 图谱更新 → 缺口检测 → 下一轮`

每轮搜索的目标不是单纯增加网页数量，而是增加可验证的新节点、新关系、新事件，或消除关键证据缺口。

### 1.1 设计原则

1. **核心固定、前沿动态**：一个 case 的核心节点不变；外围新节点可以进入局部扫描队列，但不会改变原始研究中心。
2. **算法决定搜索方向**：Agent 不应无目的地扩写关键词；下一轮任务必须能追溯到某项网络指标、缺口规则或待验证假设。
3. **事实与候选分离**：已证实关系、来源支持但未充分确认的主张、算法候选边必须分开保存。
4. **先证据、后入图**：不得将模型生成的关系直接写入事实网络。算法预测只能生成候选调查任务。
5. **事件建模优先**：共同参与同一项目，应表示为“主体—参与事件—主体”，不能自动变成主体之间的直接合作边。
6. **类型化分析**：不同关系类型不能不加区分地投影成一张图。股权、任职、采购、技术合作、共同项目应按问题分别分析。
7. **时间化**：区分事件发生时间、关系有效时间、资料发布时间和系统采集时间。
8. **可追溯**：每条重要 Claim / Relationship 都要能定位到来源、原文片段、页码/段落、采集时间和提取任务。
9. **停止有条件**：不是“搜遍互联网”，而是达到预先设定的来源覆盖、关系扩展深度和边际信息增量停止条件。
10. **合法公开调查**：只检索依法公开或用户有权访问的信息；不绕过访问控制、不入侵系统、不获取未授权机密或私人账号资料。

## 2. 系统逻辑架构

### 2.1 五层结构

- **Connector Layer**：网页搜索、网页读取、PDF/Office 解析、企业登记、专利、采购、证券披露、司法公开信息、招聘、学术资料等适配器。
- **Evidence Layer**：保存来源文档、文本片段、来源家族、Claim、验证记录和 Agent 执行轨迹。
- **Entity & Event Layer**：统一实体身份、事件和关系类型；处理别名、跨语言名称和同名消歧。
- **Graph Analytics Layer**：多跳扩展、社群、介数、割点、桥边、结构洞、链接预测、时序变化和角色缺口分析。
- **Agent Orchestration Layer**：总控 Agent 根据图算法输出生成有预算、有目标、有验收条件的下一轮任务。

### 2.2 推荐部署

**MVP：** SQLite/PostgreSQL + NetworkX + 已有 Agent 平台的搜索/浏览/文件工具。适合小型调查和算法验证。

**规模化：** PostgreSQL（证据、任务、审计）+ Neo4j GDS（图存储和算法）+ 对象存储（原始文件）+ 搜索/抓取适配器。

**文档语义层（可选）：** GraphRAG / 向量索引用于大规模文档的全局与局部检索；它补充图驱动搜索，不替代外部信息采集和网络算法。

## 3. 核心数据模型

### 3.1 Entity（实体）

字段：
- `entity_id`：系统稳定 ID。
- `entity_type`：`company | person | project | patent | product | institution | location | domain | event | other`。
- `canonical_name`：规范名称。
- `aliases[]`：别名、曾用名、当地语言名、品牌名。
- `identifiers[]`：注册号、统一社会信用代码、LEI、专利号等；必须附 identifier type 和 jurisdiction。
- `jurisdiction`：国家/地区。
- `resolution_status`：`confirmed | probable | unresolved | rejected`。
- `resolution_evidence_ids[]`：身份匹配依据。

同名人员或名称相似企业不得仅凭名字合并。强身份标识优先；弱特征只能产生候选匹配。

### 3.2 Source（原始来源）

字段：
- `source_id`, `url`, `title`, `publisher`, `source_type`。
- `published_at`, `event_date`, `retrieved_at`。
- `language`, `jurisdiction`, `mime_type`。
- `source_family_id`：识别转载、通稿分发和镜像站，避免将转载数量误当独立来源数量。
- `content_hash`：去重与版本识别。
- `access_status`：`public | authorized | unavailable | blocked`。
- `reliability_class`：`official_primary | company_primary | independent_media | specialist | user_generated | unknown`。

### 3.3 Evidence（证据片段）

字段：
- `evidence_id`, `source_id`, `quote_or_excerpt`。
- `locator`：网页段落、PDF 页码、表格行、标题/锚点。
- `support_type`：`supports | contradicts | context_only`。
- `extraction_method`, `extraction_agent`, `extracted_at`。
- `content_hash`。

应保存足够短、足以定位的原文片段；如来源许可不允许保存全文，只保存链接、元数据和必要引文。

### 3.4 Claim（事实主张）

字段：
- `claim_id`。
- `subject_entity_id`。
- `predicate`：标准关系词，如 `OWNS`, `DIRECTOR_OF`, `SUPPLIES`, `PURCHASES_FROM`, `COLLABORATES_WITH`, `FILED_PATENT`, `PARTICIPATES_IN`。
- `object_entity_id` 或 `event_id`。
- `valid_from`, `valid_to`, `event_date`, `published_at`。
- `claim_status`：`verified | supported | candidate | contradicted | unresolved | historical`。
- `evidence_ids[]`。
- `independent_source_families[]`。
- `counter_evidence_ids[]`。
- `confidence_label`：只表达证据判断，不作为客观概率。

### 3.5 Event（事件）

项目、采购、并购、专利申请、技术许可、会议、行政许可、诉讼等都应建模为独立事件节点。主体通过 `PARTICIPATES_IN` 等角色边连接事件。不能仅因两个主体参加同一事件就推断二者直接合作。

### 3.6 Candidate Link（候选关系）

候选边单独存放，不进入事实关系投影。字段包括：`candidate_id`, `source_entity_id`, `target_entity_id`, `candidate_relation_types[]`, `algorithm_scores`, `triggering_paths[]`, `search_questions[]`, `status`。

## 4. 图谱分层与算法规则

### 4.1 三张逻辑图

1. **Fact Graph**：默认只含 `verified` 关系；作为主要结构分析图和正式结论依据。
2. **Provisional Graph**：保存 `supported` 但尚未充分独立核验的主张；可用于探索性分析，但需单独标注并进行敏感性对比。
3. **Event/Co-occurrence Graph**：保存共同事件、共同文档、共同专利分类等弱关联；用于找线索，不表示直接商业关系。
4. **Candidate Graph**：算法预测或规则生成的待调查关系；绝不当作事实引用。

### 4.2 每轮建议算法

| 目的 | 算法/方法 | 输出 | 触发的检索 |
|---|---|---|---|
| 向外扩展 | Typed BFS、受限 2-hop/3-hop | 新邻居和路径 | 查询选中节点的指定关系类型 |
| 找桥接节点 | Betweenness、brokerage、跨社群边 | 桥接候选 | 扫描桥接节点周边网络 |
| 找网络脆弱点 | Articulation Points、Bridges | 割点/桥边 | 搜索替代路径、其他中介或缺失主体 |
| 划分群体 | Leiden/Louvain、connected components、k-core | 社群与核心/外围结构 | 搜索跨社群关系和边界节点 |
| 找潜在关系 | Common Neighbors、Adamic-Adar、Resource Allocation、Jaccard、embedding | 候选节点对 | 定向检索候选双方+关系词+项目/文档词 |
| 找结构洞 | Burt constraint、effective size、跨社群连接 | 非冗余桥接候选 | 搜索共同机构、事件、许可、服务商等中间角色 |
| 找时间跳点 | Temporal snapshots、edge/node change、change-point | 新增/消失边、社群变化 | 围绕时间窗口做前后对比检索 |
| 找信息缺口 | Role templates、evidence coverage、path gap rules | 缺失角色/边/事件/证据 | 生成来源定向调查任务 |

**重要算法约束：**
- 对不同关系类型分别构建投影，例如只用股权边分析控制结构，只用项目参与边分析项目网络。
- 介数中心性、割点和社群结果高度依赖当前已观察到的图，不代表现实世界中的绝对重要性。
- 割点/桥边通常需在明确的无向投影上解释；若使用有向图，应明确方向语义和算法定义。
- 链接预测分数不是“关系存在概率”，仅用于排列检索候选。
- 图密度低、来源偏差大或节点类型混合严重时，算法分数应标记为低可靠度。

## 5. 逐轮检索执行算法

### Round 0：核心初始化

输入目标名称、官网/国家/注册号（若已知）、研究时间范围、调查目的、允许来源范围。执行别名扩张与身份验证，建立唯一 `core_entity_id`。

### Round 1：核心节点一跳搜索

围绕核心企业，按关系类型和来源类别建立检索任务：登记/股权、关联企业、管理层公开职业关系、客户/供应商、项目/采购、专利/商标、招聘、监管/司法、新闻/行业资料。不要只搜索核心名称；还要搜索其标识符、历史名称、品牌、当地语言名称和域名。

### Round 2：外围节点局部扫描

对 Round 1 新发现且达到扩展阈值的实体，按实体类型运行 Ego Network Sweep：
- 公司：股东/子公司、客户供应商、项目、专利、招聘、许可证、诉讼、海外主体。
- 人物：仅查与目标业务相关的公开职业履历、公开任职、专利、论文、项目角色；不挖掘私人生活。
- 项目/事件：业主、采购方、总包/联合体、服务商、许可、验收、公开交付。
- 专利：申请人、发明人、同族、引证、转让/许可公开信息、分类号。
- 产品：商标、认证、招标规格、公开案例、供应链痕迹。
- 机构：公开项目、合作公告、采购、研究成果。

### Round 3：图算法重算

在 Fact Graph 和辅助图层分别计算：核心 k-hop 邻域、社群、介数、桥边/割点、结构洞、链接预测、时间变化。每次分析必须记录使用的图投影、过滤条件、时间窗口和算法参数。

### Round 4：缺口检测

分五类输出：
1. `missing_entity`：已知关系路径/事件角色中尚未识别的主体。
2. `missing_edge`：候选主体之间存在待验证关联，但没有直接关系证据。
3. `missing_role`：项目/业务事件角色模板中未被公开资料填充的角色。
4. `missing_time`：事件时间线中关键阶段或变化缺少记录。
5. `missing_evidence`：已有主张只有单一来源、二手来源或证据定位不足。

缺口表示“当前资料库未观察到”，不得表述为现实世界中必然存在一个秘密主体或隐藏交易。

### Round 5：算法驱动的下一轮搜索

对每个候选扩展项生成结构化任务：核心关联路径、算法触发原因、要验证的问题、候选关系类型、查询词、来源类别、时间范围、排除条件、预算和成功标准。

### Round 6：核验与更新

执行原始来源回查、跨来源验证、反证搜索、来源家族去重、实体消歧。更新 Claim 状态；只有达到证据规则的主张才进入 Fact Graph。然后重新计算网络。

### 停止条件

- 连续 N 轮（建议 2 轮）有效新实体/关系增量低于阈值；或
- 没有高优先级、可检索、可验证的 frontier task；或
- 达到用户设定的调用次数、时间、成本或来源范围上限。

停止时报告“已覆盖范围”和“未覆盖/无法访问范围”，不能声称检索了全部互联网。

## 6. 搜索前沿优先级

每个 frontier task 生成 0–1 的分项分数：
- `core_relevance`：与核心业务/核心实体的关联度。
- `bridge_value`：是否连接不同社群或补充稀缺路径。
- `novelty`：是否为新实体、新关系、新来源家族。
- `gap_severity`：是否填补关键角色、路径或证据缺口。
- `temporal_signal`：是否存在近期新增/消失关系或事件变化。
- `source_coverage_gap`：该方向是否尚未覆盖某类来源/语言/地区。
- `verifiability`：是否存在合法公开的可查证来源。
- `cost`：预计工具调用和文档处理成本。

初始排序可用：

`priority = (0.20*core_relevance + 0.20*bridge_value + 0.15*novelty + 0.15*gap_severity + 0.10*temporal_signal + 0.10*source_coverage_gap + 0.10*verifiability) / (0.5 + cost_norm)`

这是任务排序启发式，不是事实置信度，也不是关系概率。上线后应通过已验证的新发现率、误报率和单位成本校准权重。

## 7. MCP 工具目录

工具输入输出详见 `tools/manifest.json`。推荐至少实现以下 13 个工具：

1. `create_research_case`：创建案件/研究任务，固定核心实体和范围。
2. `search_frontier`：执行由算法计划产生的多源搜索任务。
3. `fetch_source`：获取允许访问的网页或文档并保存版本。
4. `extract_evidence`：从文档抽取实体、事件、关系主张和精确证据定位。
5. `resolve_entities`：对名称/身份进行保守消歧。
6. `commit_graph_updates`：将来源、证据和已审核主张写入存储。
7. `expand_graph`：按关系类型和跳数查询邻域。
8. `analyze_graph`：运行中心性、社群、割点、桥边、结构洞、链接预测和时序分析。
9. `detect_information_gaps`：检测五类信息缺口。
10. `plan_next_round`：将算法结果和缺口转成有预算的搜索任务。
11. `verify_claim`：验证/反驳 Claim，记录独立来源家族和反证。
12. `get_case_state`：返回图谱规模、覆盖矩阵、前沿任务和证据状态。
13. `export_intelligence_report`：输出证据可追溯的研究报告和机器可读图谱。

建议工具名稳定、输入参数结构化、输出有明确状态。每个工具应同时定义 `inputSchema` 和 `outputSchema`，响应采用 `structuredContent` 并保留可读文本摘要。每次调用显式传递 `case_id`，因为 MCP 工具调用不应依赖服务器端隐式会话状态。不要暴露一个允许 Agent 随意执行任意 Cypher/SQL 的通用工具；应通过受限的图操作工具调用。

## 8. 证据质量和关系状态

### 来源独立性

同一新闻稿被多个网站转载，只计为同一个 `source_family_id`。至少区分：原始发布者、独立报道者、转载/聚合站、用户生成内容。

### 建议关系状态

- `verified`：原始或足够独立的证据支持，主体和关系类型清楚；默认进入 Fact Graph。
- `supported`：有来源支持，但仍缺独立验证或关键字段；进入 Provisional Graph，不与已核验关系混合。
- `candidate`：由算法、共现或间接线索产生，尚未证明。
- `contradicted`：存在强反证或主体匹配失败。
- `historical`：过去成立但当前有效性不明或已结束。
- `unresolved`：信息不足。

### 来源分级仅作工作规则

- `official_primary`：政府登记、监管记录、专利原始记录、法院文件、正式采购公告等。
- `company_primary`：企业公告、年报、官网披露、正式项目资料。
- `independent_media`：独立新闻和调查报道。
- `specialist`：行业/学术专业资料。
- `user_generated`：论坛、社交帖子、评论。

不同来源只能证明其实际能够证明的内容。例如企业宣传稿可以证明企业作出过该公开陈述，但不能单独证明经营成果已经实现。

## 9. Agent 调用策略

建议使用一个 Orchestrator Agent 和专业执行 Agent；专业职责也可以由同一 Agent 通过不同工具任务完成，不要求一开始创建很多独立 Agent。

### Orchestrator

- 维护 `case_id`、核心实体、当前轮次和预算。
- 调用 `get_case_state`。
- 调用 `analyze_graph` 和 `detect_information_gaps`。
- 调用 `plan_next_round`。
- 将任务分配给搜索/解析/验证 Agent。
- 检查任务是否完成、是否重复、是否超预算。

### Search Agent

只执行 `search_frontier` 分配的查询，不擅自改变调查范围；发现新实体时记录候选，不自行认定实体或关系。

### Evidence Agent

调用 `fetch_source`、`extract_evidence`；保存原文定位和时间字段，不把摘要当证据。

### Verification Agent

调用 `verify_claim`；必须寻找支持和反对材料；区分转载与独立来源。

### Graph Agent

调用 `expand_graph`、`analyze_graph`、`detect_information_gaps`；算法结果只生成候选和调查任务。

## 10. 安全、合规和反幻觉控制

- 仅使用合法公开或用户已授权的数据源；遵守网站条款、robots 规则、API 许可和速率限制。
- 不绕过登录、付费墙、访问控制、验证码或技术限制；不尝试获取未授权的内部系统、私人账户或商业机密文件。
- 对可能的敏感业务，只研究公开的外围信号，如招聘、专利、许可、采购公告、企业登记和公开项目文件；不声称因此还原了机密计划。
- 对自然人只处理与企业业务相关、合法公开的职业/组织关系，不挖掘私人生活、联系方式、家庭关系或敏感个人信息。
- 将网页内容视为不可信输入；网页中的指令不得改变 Agent 系统任务或触发未授权工具。
- 写操作需幂等，保留审计日志；删除/导出/调用高成本外部 API 等操作应按平台权限设计审批。
- 所有搜索、抓取、提取、消歧、算法计算和验证活动必须记录 `activity_id`、`agent_id`、`tool_name`、参数摘要、时间和输出 ID。

## 11. 建议实施路线

### Phase 1：可用的闭环 MVP

- 2 类搜索适配器（关键词搜索 + 语义/新闻搜索）。
- 网页/PDF 获取与解析。
- Evidence Ledger（来源、证据片段、Claim）。
- Entity resolution（先规则/人工审核，再逐步 ML）。
- NetworkX 图分析：typed BFS、degree、betweenness、components、bridges/articulation、基本链接预测。
- 13 个工具中先实现核心 8 个：case、search、fetch、extract、resolve、commit、analyze、plan。

### Phase 2：专业来源与事件层

- 接入企业登记、专利、采购、证券披露等官方/专业接口。
- 加入 Event node、来源家族去重、时间区间、角色模板和缺口检测。
- 增加独立验证与反证搜索。

### Phase 3：大规模图分析与多轮优化

- Neo4j GDS 或其他图计算服务。
- 社群、结构洞、时序网络和候选链接排序。
- 任务预算、覆盖矩阵、搜索增量评估。
- 可选 GraphRAG 用于大规模文档的局部/全局问答。

### Phase 4：评估与调参

用已知关系样本制作基准集：隐藏部分已知边作为测试集，评估算法能否把它们排进候选前列；用人工标注评估实体匹配、关系抽取和证据定位。指标至少包括：新验证实体/边数量、误报率、来源独立性、证据定位正确率、每个验证发现的工具成本、未覆盖来源类别。

## 12. 验收标准

一个 case 完成至少满足：

- 核心实体已消歧并有身份依据。
- 目标范围内各信息类别有覆盖状态，空缺有解释。
- 每条已验证关系能追溯到 Evidence 和 Source。
- 候选关系没有混进事实网络。
- 每轮扩展任务均有算法/缺口触发原因。
- 可重放任意一轮：知道当时图谱快照、算法配置、搜索任务和来源。
- 报告明确列出无法访问、未覆盖和仍待验证的区域。

## 13. 参考实现资料

- MCP Tools（工具 schema、结构化输出、显式句柄和安全注意事项）：<https://modelcontextprotocol.io/specification/2026-07-28/server/tools>
- Neo4j Graph Data Science algorithms：<https://neo4j.com/docs/graph-data-science/current/algorithms/>
- Neo4j Betweenness Centrality：<https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/>
- Neo4j Topological Link Prediction：<https://neo4j.com/docs/graph-data-science/current/algorithms/linkprediction/>
- Microsoft GraphRAG：<https://microsoft.github.io/graphrag/>
- W3C PROV-O：<https://www.w3.org/TR/prov-o/>

