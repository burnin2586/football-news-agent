# Football News Agent - DEVLOG

按日期记录关键里程碑、架构权衡与踩坑复盘。

---

## 2026-12-13 | 立项、MVP 全管线实现与首次联机实测

### 架构与选型决策
- **痛点与范围**：聚焦 **阿森纳（Arsenal）** 与 **巴塞罗那（FC Barcelona）**，过滤广告、博彩与小报传闻，每日输出清爽邮件晨报。
- **数据源混合架构**：以零成本信源（BBC Sport、The Guardian、ESPN FC、Google News 定向检索与 Reddit Tier 版块）为主干，搭配可插拔的第三方按量付费 X API 采集器（默认适配 `twitterapi.io`，单次拉取账号数和条数设硬上限，跨主队共享记者如 Fabrizio Romano 自动去重仅查一次）。未配置 `X_API_KEY` 时零报错跳过。
- **LLM 摘要与空 Key 预览**：采用 OpenAI 兼容 HTTP 接口（可直接填 Gemini、OpenAI、DeepSeek 或 OpenRouter Key），在代码层强制校验每条输出必须引用输入素材的真实 URL 防止幻觉链接。未配置 `LLM_API_KEY` 时自动切换为规则分组预览模式，确保无 Key 状态下也能完整跑通本地 `--dry-run`。
- **发信通道**：默认 `EMAIL_PROVIDER=auto`，优先调用 **Resend API**，若 Resend 未配置或发送异常则自动回退至 **Gmail SMTP**。配套 GitHub Actions 工作流（每日北京时间 08:00 触发，支持手动 `workflow_dispatch` 干跑或实发）。

### 本地验证与联机实测踩坑
- **单元测试**：`.venv/bin/pytest -v` 全部 7 项通过（覆盖双主队配置加载、博彩与小报黑名单拦截、URL 规范化与近重复标题去重、X API 缺 Key 降级与共享记者去重、LLM 假链接拦截、Resend 优先及失败回退 Gmail SMTP、离线端到端干跑）。
- **联机 `--dry-run` 实测**：在未填任何 API Key 状态下成功采集阿森纳原始 120 条（清洗留 5 条）与巴萨原始 171 条（清洗留 4 条），并生成 `output/latest_digest.html` 与 `output/latest_digest.md`。
- **实测发现并已修复的问题**：
  1. Google News 默认检索包含「How to watch / streaming options」与 Sky Sports「Paper Talk」低质噪音，已加入黑名单，并给 Google News 查询串补上 `when:1d` 精准锁定近 24 小时。
  2. Reddit 公开接口对无认证客户端存在 403/429 限流，修正了 Reddit RSS 降级路径（`/r/{sub}/.rss`）并补充 ESPN FC 免限流 RSS 源作为稳定兜底。
  3. 给 RSS 采集器增加超时重试与精简错误提示，避免个别站点握手超时影响整体发报。

### 下一步
- 填入 `RESEND_API_KEY`（或 Gmail SMTP App Password）、`EMAIL_TO` 及任意一家 `LLM_API_KEY`，执行 `.venv/bin/python -m src.main --send` 验证首封真实中文晨报邮件。
- 按需补充 `X_API_KEY` 激活白名单跟队记者的 X 原推文补充层。

---

## 2026-12-21 | 移除巴萨配置，全面聚焦阿森纳新闻深度梳理

- **范围收敛**：按用户要求彻底移除巴塞罗那全部信源、记者与测试配置，专注把阿森纳单一主队的信息质量与梳理体验做深。
- **阿森纳信源增强**：
  - 白名单记者扩充至 10 位（补充 John Cross 与 Arseblog），X API 单次上限同步收紧至 15 个账号。
  - 新增 **Arseblog News RSS**（高质量枪手每日新闻与赛前发布会提炼源）与 **Google News 阿尔特塔/伤病/续约定向检索**（`when:1d`），并更新现役一线队与体育总监关键词列表。
- **梳理结构升级**：
  - 将模板标题改为动态读取配置（自动呈现「阿森纳每日晨报」），增加 LLM 生成的顶部「今日一句话速览（`tldr`）」。
  - 正文从 3 类细化为 4 类：「官方与赛况要闻」「转会与续约进展」「伤病与赛前备忘」「深度观察与队内动态」，每期最多保留 10 条高价值条目。
- **信噪比深度治理（联机实测后加固）**：
  - 联机抓取阿森纳近 24 小时 153 条动态时，发现 Google News 会把链接包装为 `news.google.com` 导致搬运站绕过域名黑名单。已新增 `blocked_publishers`（拦截 CaughtOffside、Football365、GiveMeSport、Sports Mole、Legit.ng、now.arsenal 等搬运标题党）与 `trusted_publishers`（自动识别 BBC、The Athletic、The Guardian、Arseblog、Sky Sports、ESPN 等权威发布商并提权），并补全回归单元测试（7/7 通过）。
- **落地进球 / 精彩集锦 GIF 模块（方案 A）**：
  - 实现 `src/collectors/highlights.py`：订阅阿森纳官方 YouTube 与 Sky Sports Premier League RSS，单球短视频优先排序，支持 YouTube Chapters 进球时间戳定位、`yt-dlp` 局部切片、`ffmpeg` 两遍调色板压制（480px / 10fps，超 2.5 MB 自动降码重压），并打通 Resend 与 Gmail SMTP 的内联 `cid:` GIF 附件发送。
  - 新增 3 项单元测试（YouTube RSS 排序过滤、章节窗口定位、本地真实 `ffmpeg` 压制 `GIF89a` 及 Resend 内联 CID 附件载荷），全部 10/10 测试通过。
  - **联机实测发现**：YouTube RSS 精准抓出阿森纳官方 2 条单球短视频（`WHAT A FIRST ARSENAL GOAL FOR TZOLIS`、`ODEGAARD FORCES MAN UTD OWN GOAL!`），但匿名环境调用 `yt-dlp` 触发了 YouTube 的 `Sign in to confirm you're not a bot` 校验；管线已按设计自动降级为官方视频封面图 + 直达观看链接，并预留可选的 `YTDLP_COOKIES_FROM_BROWSER` / `YTDLP_COOKIES_FILE` 环境变量供用户按需提供已登录会话。

---

## 2026-12-27 | v2 架构重构：升级为阿森纳五维战略情报聚合与动作推演平台

### 核心架构转向
- **问题重定义**：从「每日被动新闻摘要邮件」重构为「有状态的单俱乐部战略情报（OSINT）与未来动作推演系统」，同时作为 `lyuboning.com` 多源情报聚合与规则建模的公开作品集样板。
- **范围取舍**：按用户确认砍掉 v1 进球 GIF 模块与 `yt-dlp` 依赖，保留高信噪比新闻清洗与 Resend/SMTP 双通道发信作为新平台的采集与研报出口子模块。
- **四层有状态架构落地**：
  1. **慢变量基准账本（`config/baseline.yaml` + SQLite `baseline_*` 表）**：内置欧足联 70% SCR 阵容成本率核算、Hale End 青训纯利润杠杆、管理层三角决策画像（KSE / Andrea Berta / Mikel Arteta）及一线队 16 人合同、周薪、账面剩余摊销与负荷风险表，自动计算 <=24 个月合同红线预警，并提供「自动提取变动建议 + 人工一键审批入账」闭环。
  2. **五维异构信号采集与分类（`src/collectors/` + `src/processor/classifier.py`）**：按「金融与PSR / 管理与合同 / 战绩与负荷 / 舆论与放风 / 社区与情绪」分流定向信源，新增 `football-data.org` 结构化赛程负荷连接器，以及实体抽取与情绪/吹风打标。
  3. **动态假设推演引擎（`src/engine/`）**：内置 7 日多记者协同放风检测器（Briefing Radar）与 5 条可证伪动作推演命题；默认零 API Key 下即可基于规则与五维证据链计算置信度、趋势与依据，配置 `LLM_API_KEY` 后无缝升级为 LLM 竞争性假设深度推演与五维周期研报生成。
  4. **本地优先 Web 情报工作台（`src/web/app.py` + `templates/dashboard.html`）**：基于 `FastAPI` 构建无外部 CDN 依赖的单页分析台与标准 REST API，配合 `init-db` / `ingest` / `report` / `serve` 四大 CLI 子命令。

### v2.1 升级（经 `/grill-me` 对齐 7 项核心决策后一次性落地）
- **定位升级**：兼顾个人阿森纳深度推演与 `lyuboning.com` 公开作品集展示。
- **确定性财务沙盘（`src/engine/financial_simulator.py`）**：落地英超/欧足联 5 年摊销上限、8% 佣金与 Hale End 青训 £0 纯利润核算模型，前端提供带 3 套阿森纳预设的交互式 SCR/PSR 沙盘，并将财务可行性评分直接接入假设推演引擎。
- **信源纯净度与社区补齐**：Google News 切换为 `strict_publisher_whitelist: true` 严格白名单准入（彻底拦截 Mid-Day / VAVEL / NewsBreak 等搬运站）；新增 Arseblog、Cannon Stats 与 Arsenal Vision 开源社区 RSS，并在工作台加入「手动 OSINT 投喂箱（`POST /api/signals/manual`）」。
- **推演历史与公开胜率**：新增 `hypothesis_history` 表、前端 SVG 置信度趋势折线、事后手动结算（命中/部分命中/证伪）与公开胜率统计。
- **双语切换与只读静态站导出（`src/delivery/static_exporter.py`）**：工作台与 SCR 沙盘支持一键 `中文 / EN` 切换；新增 `export-static` 命令导出零风险只读 `dist/index.html + snapshot.json`（纯前端 SCR 沙盘保持 100% 可交互），零成本直挂 `arsenal.lyuboning.com`。
- **与 `lyuboning.com` 生产站打通（方案 1 · 独立仓库 + 共享 Cloudflare R2）**：
  - Python 侧新增 `upload_snapshot_to_r2()`（纯 `httpx` PUT Cloudflare R2 REST API，写入 `auto-news-digest/arsenal-intel/snapshot.json` 与每日归档），并将 `.github/workflows/daily_digest.yml` 切换为独立仓库模式（含 `actions/cache` 持久化 SQLite 历史轨迹）。
  - `mywebsite` 侧新增 `lib/footballIntelTypes.ts`、`lib/footballIntelStore.ts`（复用现有 `AUTO_NEWS_DIGEST` R2 绑定 + 本地 `data/football-intel/snapshot.json` 兜底）、原生浅色编辑风格组件 `components/FootballIntelClient.tsx` 及动态路由 `app/projects/football-news-agent/page.tsx`，同步点亮 `data/projects.ts` 03 号卡片与 `sitemap.ts`（11/11 pytest + ESLint 0 error + Next.js 15 production build 全部通过）。

---

## 2026-12-30 | v2.2 升级：接入零 Key 三源专业球员数据层（FPL + ESPN 四线 + Transfermarkt JSON）

### 实测排雷与数据源定型
- 针对 2026/27 赛季阿森纳一线队逐源探针实测，直接淘汰已失效或高维护风险方案：Understat 2026 赛季页面与 XHR 返回错误页；FotMob 直接 API 返回 404 且移除 `__NEXT_DATA__`；Transfermarkt 普通 HTML 触发 202 AWS WAF。
- 最终落地纯 `httpx`、零 API Key、零新增第三方依赖的三源互补组合：
  1. **英超官方 FPL API（`bootstrap-static/`）**：全量 109 字段覆盖英超出场分钟、首发、每 90 分钟 `xG/xA/xGI/xGC`、防守贡献（`defensive_contribution_per_90`、抢断/夺回球权/解围封堵）与官方伤病复出预期。
  2. **ESPN 公开 JSON 接口（`site.api.espn.com`）**：覆盖英超、欧冠、足总杯、联赛杯四线赛程，通过单场 `summary` 换人时间戳精准计算欧冠与杯赛分钟，并按 `event_id` 持久化缓存至 SQLite `espn_match_cache`（仅增量拉取新完赛场次）。
  3. **Transfermarkt 内部 JSON 接口（`tmapi-alpha.transfermarkt.technology`）**：两次请求（`/club/11/squad` + 批量 `/players?ids[]=`）每周低频拉取德转身价、历史最高/涨跌幅、合同到期日与最近续约时间，并自动与 `baseline.yaml` 比对生成 `baseline_proposals`。

### 架构与可视化落地
- **后端与状态库**：新增 `src/collectors/player_stats.py`、`PlayerMetricsRecord`/`PlayerStatsSyncMeta` 模型、SQLite `player_metrics` 与 `espn_match_cache` 表，以及独立 CLI `sync-players` 与 API `/api/players`、`/api/players/sync`。支持单源 403/超时的断点兜底（保留上次本地快照）。
- **实测纠偏价值**：首轮联机同步匹配 25/25 球员并缓存 26 场四线正式比赛，直接识别出加布里埃尔（2205'）、厄德高（1894'）、赖斯（1886'）为真实高负荷核心，同时修正了仅看英超误判约克雷斯（英超 338' + 欧冠 415' + 杯赛 195' = 948'）的偏差，并自动生成 4 条合同到期日差异提案（萨卡、廷贝尔、埃泽、梅利耶）待人工审阅。
- **双端图表升级**：在本地 `templates/dashboard.html` 与 `lyuboning.com` 的 `components/FootballIntelClient.tsx` 同步新增两张浅色图表（四线出场负荷堆叠条形图 + 周薪与每 90 分钟进攻/防守产出散点图），并在一线队总表补齐四线分钟、本季产出、德转身价与官方伤停提示。

