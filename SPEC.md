# Arsenal Strategic Intelligence Platform - SPEC (v2.1)

- **项目目录**：`projects/football_news_agent/`
- **版本演进**：2026-12-13 立项 v1 每日新闻邮件 -> 2026-12-27 重构为 v2 五维情报平台 -> 2026-12-27 升级为 v2.1 公开作品集样板版 -> 2026-12-30 升级为 **v2.2 三源专业球员数据层**
- **状态**：v2.2 落地完成
- **形态定位**：**「本地写 + 公网只读静态快照」双模式架构**。本地运行 `FastAPI` + `SQLite` 完整读写工作台（情报采集、手动投喂、账本审批、命题结算）；通过 `export-static` 一键导出零风险纯静态站（`dist/index.html + dist/snapshot.json`），内置纯前端可交互 SCR/PSR 财务沙盘与中/英一键切换，零运维成本直挂 `arsenal.lyuboning.com`。

---

## 1. 核心问题定义

单纯按天汇总新闻只能回答「过去 24 小时发生了什么」，无法回答真正有决策价值的问题：**在财务红线、管理层行事风格、合同到期周期、赛程负荷与舆论压力的共同约束下，阿森纳下一步最可能采取什么动作？**

本平台通过「慢变量基准账本 + 快变量五维信号入库 + 竞争性假设推演（ACH）」三层闭环，持续追踪并预测阿森纳在**转会引援、核心续约、冗员/青训套现、密集赛程战术轮换与管理层运营**上的下一步动作。

---

## 2. 四层系统架构

### 第一层：半自动结构化基准账本（慢变量底座）
由 `config/baseline.yaml` 定义初始基准并同步至本地 `SQLite`（`data/arsenal_intel.db`），避免大模型脱离财务与合同事实空想：
1. **财务与 PSR 基准**：英超 PSR 三年亏损上限与欧足联 70% 阵容成本率（SCR）估算、营收量级、总薪资盘子、年度转会摊销规模、顶薪锚点，以及「青训纯利润（账面净值 £0）」与「外购剩余摊销值（出售回本线）」核算规则。
2. **管理层决策画像**：KSE（长期资产增值与欧冠现金流导向、冬窗谨慎避免溢价恐慌买人）、Andrea Berta（欧洲经纪人网络、解约金与分期结构设计、严守剩 24 个月续约或出售决策门）、Mikel Arteta（高对抗多位置属性偏好、对核心 14 至 15 人高度依赖带来的负荷隐患）。
3. **阵容合同与摊销底表与确定性 SCR/PSR 沙盘引擎（`src/engine/financial_simulator.py`）**：
   - 主力与关键轮换球员的位置、年龄、合同到期年、估算周薪、估算剩余账面价值、青训纯利润标记与阵容角色。系统自动计算**合同剩余月数预警（24 个月决策门）**；当新情报提及续约、转会或长期伤病时，自动生成 `baseline_proposals` 待人工在看板一键确认或修改 YAML，绝不静默篡改底表。
   - **交互式「引援 / 续约 / 出售」SCR & PSR 沙盘计算器**：实时模拟单笔引援（转会费、合同年限、周薪）、主力续约涨薪或球员出售（自动扣减剩余账面摊销，Hale End 青训按 100% 纯利润核算），精确算出对欧足联 70% SCR 红线的百分比冲击与年度 PSR 影响，输出确定性财务可行性评级（`feasible` / `tight` / `breach`）并直接联动推演引擎打分。

### 第二层：五维异构信号采集、严格白名单准入与手动投喂箱
所有抓取内容经去重、严格发布商准入与反噪音过滤后，按五个维度结构化写入 `signals` 表，形成 7 天 / 30 天滚动情报记忆：
1. **严格白名单准入制**：Google News 定向查询强制启用 `strict_publisher_whitelist: true`，仅放行 `trusted_publishers` 白名单内媒体（BBC、The Athletic、The New York Times、The Guardian、Arsenal.com、Arseblog、Evening Standard、Sky Sports、ESPN、The Telegraph、The Times、Financial Times、Swiss Ramble 等），彻底杜绝低质搬运站混入公开展示。
2. **稳定阿森纳社区信源 + 手动投喂箱**：弱化对限流严重的未认证 Reddit 接口依赖，引入 **Arseblog / Arsecast**、**Arsenal Vision Podcast**、**Cannon Stats** 与 **AST** 公开 RSS 作为社区与深度观察信源；同时在工作台内置**手动 OSINT 投喂箱（`POST /api/signals/manual`）**，支持粘贴 Swiss Ramble 长文、核心 X 推文或高赞 `r/Gunners` 讨论链接/摘要，一键归类入库并触发推演重算。
1. **金融维度（`finance`）**：阿森纳控股（Companies House）财报节点、Swiss Ramble / Kieran Maguire / The Athletic 足球财务分析、PSR/SCR 规则动态、商业赞助与欧冠奖金测算。
2. **管理与人事维度（`management`）**：KSE、体育总监 Andrea Berta、教练组/医疗/青训主管人事变动，以及球员续约谈判进展。
3. **球队战绩与阵容负荷（`performance`）**：对接 `football-data.org` 免费结构化赛事接口（英超与欧冠赛果、积分排名、未来 5 场赛程密度与间隔天数），并叠加**零 Key 三源专业球员数据采集器（`src/collectors/player_stats.py`）**：
   - **英超官方 FPL API**：拉取全队英超出场分钟、首发次数、每 90 分钟 `xG/xA/xGI/xGC`、防守贡献（`defensive_contribution_per_90`、抢断、夺回球权、解围拦截封堵）以及官方伤病状态与复出预期。
   - **ESPN 公开 JSON 接口**：覆盖英超、欧冠、足总杯、联赛杯四线赛程，按单场 `event_id` 增量缓存至 SQLite `espn_match_cache`，结合换人时间精准累加全赛事出场分钟与近 30 天负荷。
   - **Transfermarkt 内部 JSON 接口（`tmapi-alpha`）**：每 7 天低频批量同步一线队注册名单、官方合同到期日、续约日期与德转身价涨跌幅；自动与 `baseline.yaml` 比对，有出入即生成 `baseline_proposals` 待人工审批，绝不静默篡改底表。
4. **舆论与放风轨迹（`media`）**：追踪 Ornstein、Mokbel、Charles Watts、James McNicholas、Amy Lawrence、Simon Collings、Romano、Arseblog 等白名单信源（RSS + 可选按量 X API）。内置**协同放风检测器（Briefing Detector）**：当 7 天内 2 位及以上 Tier 1/2 记者围绕同一目标或议题密集发声时，自动标记为疑似俱乐部/经纪人主动吹风信号。
5. **社区情绪与结构性诉求（`community`）**：采集 `r/Gunners` 与阿森纳球迷信托（AST）/核心球迷专栏议题，区分「赛后 24 小时情绪波动」与「持续多周的结构性共识诉求」，并在推演引擎中按管理层真实敏感度赋权。

### 第三层：动态假设推演引擎、历史轨迹与公开胜率结算
在 `hypotheses`、`hypothesis_evidence` 与 `hypothesis_history` 表中持续维护活跃动作命题（由 `config/hypotheses_seed.yaml` 初始化，亦可在 Web 看板新增）：
- 每条命题包含：所属动作类型、当前置信度（`0-100%`）及趋势、**历史置信度轨迹快照（前端渲染 SVG 趋势折线）**、预计动作窗口、确定性财务可行性评分、底层财务/管理约束、关键触发指标、证伪条件，以及**事后结算状态（`active` / `confirmed` 命中 / `partial` 部分命中 / `falsified` 证伪 + 复盘结论）**与公开校准胜率统计。
- **双模式推演**：
  - **规则与证据链匹配模式（默认零 API Key 可运行）**：结合基准账本（SCR 财务余量、合同红线、赛程密度、协同放风簇）与五维关键词信号自动挂载支持（`supports`）或削弱（`weakens`）证据，动态微调置信度并写入 `hypothesis_history`。
  - **LLM 五维交叉推演模式（配置 `LLM_API_KEY` 后激活）**：读取基准账本与近 7 至 30 天五维入库信号，按竞争性假设法更新各命题置信度、撰写中文推演逻辑、提取 `baseline_proposals` 账本更新建议，并强制校验每条证据 URL 真实性。
- **周期综合推演研报**：按周或赛后一键生成五维交叉战略研报（存入 `strategic_reports` 表，同时导出 Markdown/HTML 并支持通过 Resend 优先、Gmail SMTP 备选发送邮件简报）。

### 第四层：双语本地工作台、只读静态站导出与 CLI
- **Web 工作台（`FastAPI` + 零构建单页界面，支持一键中/英切换）**：
  1. **态势顶栏**：SCR 财务水位、24 个月合同红线、近 7 日五维信号计数、公开推演胜率统计、一键中/英切换及刷新/导出按钮。
  2. **动态假设看板**：命题卡片、SVG 置信度趋势折线、预测时间窗、财务可行性标签、正反证据链，支持新建自定义命题与事后手动结算复盘。
  3. **交互式 SCR / PSR 财务沙盘**：输入模拟引援（转会费/年限/周薪）、核心续约涨薪与出售球员（联动阵容底表自动扣减账面剩余摊销或按青训纯利润计提），实时展示红线仪表盘与合规结论（本地与公网静态版均 100% 可交互）。
  4. **五维情报流、放风雷达与手动投喂箱**：按五维与可信度筛选，高亮协同放风簇，本地模式支持直接粘贴外部 OSINT 线索一键入库。
  5. **金融与阵容合同账本 & 周期战略研报舱**：24 个月合同红线表、提案审批流及历史研报阅览/发信。
- **只读静态站导出（`export-static`）**：生成 `dist/index.html` 与 `dist/snapshot.json`，自动隐藏所有写操作按钮，保留完整只读浏览、中/英切换与纯前端交互式 SCR 沙盘，零服务器运维直挂 `arsenal.lyuboning.com`。
- **CLI 子命令**：`init-db` / `ingest` / `sync-players` / `report` / `serve` / `export-static`。

---

## 3. 目录结构

```text
projects/football_news_agent/
├── SPEC.md
├── DEVLOG.md
├── README.md
├── pyproject.toml
├── .env.example
├── config/
│   ├── clubs.yaml             # 五维信源、白名单记者与反噪音黑白名单
│   ├── baseline.yaml          # 金融 PSR、管理层画像与一线队合同/摊销基准底表
│   └── hypotheses_seed.yaml   # 初始追踪的阿森纳未来动作推演命题
├── data/                      # 本地 SQLite 数据库 (gitignored)
├── src/
│   ├── main.py                # CLI 入口 (init-db / ingest / report / serve)
│   ├── models.py              # 五维信号、基准账本、推演命题与研报模型
│   ├── config_loader.py       # YAML 配置加载器
│   ├── storage/
│   │   └── db.py              # SQLite 状态库 Schema 与 CRUD
│   ├── collectors/
│   │   ├── rss.py             # 五维定向 RSS / Google News / 权威媒体采集
│   │   ├── reddit.py          # r/Gunners 社区讨论与情绪信号采集
│   │   ├── x_api.py           # 可插拔按量 X API 跟队记者推文采集
│   │   └── football_data.py   # football-data.org 赛果、积分与未来赛程负荷采集
│   ├── processor/
│   │   ├── filter.py          # 去重与博彩/小报/伪装搬运站硬过滤
│   │   └── classifier.py      # 五维归类、实体识别与社区情绪/放风打标
│   ├── engine/
│   │   ├── briefing_detector.py # 7 日多记者协同放风检测与合同/赛程规则评估
│   │   └── inference.py       # 动态假设证据链推演 + 账本变动提议 + 周期研报生成
│   ├── delivery/
│   │   ├── renderer.py        # 周期研报 HTML + Markdown 渲染
│   │   └── email_sender.py    # Resend 优先 + Gmail SMTP 备选发信
│   └── web/
│       └── app.py             # FastAPI REST API 与本地情报看板服务
├── templates/
│   ├── dashboard.html         # 本地优先五维情报与推演工作台界面
│   └── digest.html.j2         # 周期战略推演研报邮件模板
└── tests/
    └── test_pipeline.py       # 状态库、五维分类、规则/LLM 推演与 Web API 自动化测试
```

---

## 4. 非目标清单（本阶段明确不做）

- 进球视频与 GIF 切片（已按 v2 取舍移除，集中复杂度服务战略情报与动作推演）
- 多俱乐部泛化与多租户账号体系（当前百分百深耕阿森纳单队推演精度）
- 全自动无人审核覆盖财务与合同底表（慢变量坚持「自动提议 + 人工确认」，守住推演数据可信度）

---

## 5. 可验证的完成标准（Definition of Done）

1. **状态库与基准账本闭环**：执行 `init-db` 能将财务 PSR、管理层画像、阵容合同表与初始推演命题完整写入 SQLite，自动标出合同剩余不足 24 个月的球员与青训纯利润资产。
2. **五维采集与零 Key 推演闭环**：在不配置任何付费 API Key 的情况下，执行 `ingest` 能完成五维信号抓取、去重入库、协同放风检测与假设证据链更新；执行 `report` 能生成包含五维交叉依据的战略研报。
3. **Web 情报看板可用性**：执行 `serve` 启动本地服务，`FastAPI` 各接口（`/api/overview`、`/api/hypotheses`、`/api/signals`、`/api/baseline`、`/api/proposals/{id}/decide`、`/api/reports/generate`）与前端看板全部响应正常。
4. **自动化测试覆盖**：`pytest` 覆盖 SQLite 幂等入库、五维信号分类、24 个月合同红线与放风簇识别、LLM 假链接拦截、账本审批流、邮件双通道回退以及 FastAPI 核心接口。
