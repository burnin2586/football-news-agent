# Arsenal Strategic Intelligence Platform (v2)

阿森纳五维战略情报聚合与俱乐部动作推演平台。通过「慢变量基准账本（金融 PSR/SCR + 管理层画像 + 阵容合同摊销）+ 快变量五维信号采集 + 竞争性假设推演（ACH）」，持续追踪并推演阿森纳在**转会引援、核心续约、冗员/青训套现、密集赛程轮换与管理层布局**上的下一步动作。

完整设计见 [SPEC.md](SPEC.md)，演进记录见 [DEVLOG.md](DEVLOG.md)。

## 快速上手

### 1. 安装依赖

```bash
cd projects/football_news_agent
uv sync
```

### 2. 初始化本地情报状态库（SQLite）并拉取五维情报

无需配置任何 API Key 即可启动（自动使用五维零成本信源 + 规则证据链推演引擎）：

```bash
# 初始化 SQLite，载入财务 PSR、管理层画像、16 人核心阵容合同底表与 5 条初始推演命题
uv run python -m src.main init-db

# 拉取五维情报、执行协同放风检测并更新所有动作推演命题
uv run python -m src.main ingest
```

### 3. 启动本地 Web 情报工作台

```bash
uv run python -m src.main serve
```

浏览器打开 `http://127.0.0.1:8000`，支持顶部一键 **中文 / EN 切换**，包含五大核心工作舱：
1. **动态动作推演看板**：实时查看每条命题的置信度、SVG 历史趋势折线、SCR 财务可行性标签、正反五维证据链，支持在线新增自定义命题与事后结算（命中 / 部分命中 / 证伪 + 公开胜率统计）。
2. **交互式 SCR / PSR 财务沙盘**：内置 3 套阿森纳真实交易场景预设，按英超/欧足联最高 5 年摊销、8% 经纪人佣金与 Hale End 青训纯利润规则，实时模拟引援、续约与出售对 70% SCR 红线的精确冲击。
3. **五维情报流、放风雷达 & 手动投喂箱**：严格白名单准入（清除低质搬运站），接入 Arseblog / Cannon Stats / Arsenal Vision 稳定社区源；本地模式下支持一键粘贴 Swiss Ramble / X / Reddit 线索立即入库并刷新推演。
4. **金融与阵容合同账本**：查看 24 个月合同决策门预警、青训纯利润资产标记，并对自动提取的「账本变动建议」一键批准或忽略。
5. **周期战略研报舱**：一键生成五维交叉推演研报，支持在线阅览与发送邮件。

### 4. 一键导出只读静态展示站（直挂 `lyuboning.com` / Cloudflare Pages）

```bash
uv run python -m src.main export-static
```

命令会在 `dist/` 生成 `index.html` 与 `snapshot.json`：自动隐藏全部写操作按钮、不含任何密钥或未审批内部草稿，同时保留完整的五维筛选、历史趋势折线、中/英一键切换以及 **纯前端实时可交互的 SCR / PSR 财务沙盘**，零运维成本直接部署至 `arsenal.lyuboning.com`。

### 5. 命令行生成周期研报（与可选邮件发送）

```bash
# 生成 output/latest_report.md 与 output/latest_report.html
uv run python -m src.main report

# 先同步最新五维信号再生成研报，并通过 Resend（优先）或 Gmail SMTP（备选）发往邮箱
uv run python -m src.main report --ingest-first --send
```

## 可选 API 增强（`.env`）

复制 `.env.example` 为 `.env`，按需填入即可自动激活对应增强层：
- `LLM_API_KEY`（兼容 Gemini / OpenAI / DeepSeek / OpenRouter）：将假设推演与周期研报从「规则证据链引擎」升级为「LLM 五维交叉深度推演」。
- `FOOTBALL_DATA_API_KEY`（`football-data.org` 免费 Key）：接入英超/欧冠官方积分榜、近期赛果与未来 14 天赛程负荷指数。
- `X_API_KEY`（默认适配 `twitterapi.io`）：补充 Ornstein、Mokbel、Watts、Swiss Ramble、Kieran Maguire 等白名单账号原推文。
- `RESEND_API_KEY` / `SMTP_*` + `EMAIL_TO`：开启研报邮件推送。

## 运行自动化测试

```bash
uv run pytest -v
```
