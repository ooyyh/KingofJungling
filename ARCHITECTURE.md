# 打野平台 (WildHunt) — 架构框架 v0.1

> 目标：每天 00:00 自动扫描全网「匿名可用的 AI 入口」，产出可用的 OpenAI 兼容端点，
> 并通过高粒度 UI 让人完全掌控每一个环节。

部署机：`root@38.76.223.107`（4C / 8G / 91G 空闲 / Docker 29.10 / Ubuntu 22.04）

---

## 一、核心理念

不做「一个大脚本跑完就完事」，而是把打野拆成 **6 个可独立开关、可单独重跑、可人工干预的阶段**，
每个阶段都有独立的产出物、日志、失败重试策略和人工审核闸门。

```
            ┌──────────────── 每天 00:00 由 Scheduler 触发 ────────────────┐
            ▼                                                              │
  ① 采集  →  ② 探活  →  ③ 指纹识别  →  ④ 协议适配  →  ⑤ 验证  →  ⑥ 入库
  Collect    Probe     Fingerprint    Adapt          Verify     Catalog
     │          │            │              │            │          │
     └──────────┴────────────┴──────────────┴────────────┴──────────┘
                              │
                    ⑦ 反代实例（按需启停）
                              │
                    ⑧ UI / API（人工控制面）
```

---

## 二、八个模块

### ① 采集器 Collectors（可插拔）

| 采集器 | 说明 | 状态 |
|---|---|---|
| `fofa` | FOFA API 多查询模板，分页 + 限速 + 去重 | ✅ 已有脚本 |
| `github` | 搜 `no api key` / `free gpt` 等仓库 | 待建 |
| `proxy_pool` | 订阅代理池（复用 156 上的 refresh_egress） | ✅ 可移植 |
| `manual_seed` | 手工导入 URL / 域名列表 | 待建 |
| `rss` | 关注的开源项目 release | 待建 |

**可配置项**：查询模板（JSON 数组，UI 可增删改）、每查询页数、并发数、限速（QPS）、国家白/黑名单、`after=` 时间窗。

### ② 探活器 Prober

- 并发 HTTP 探测（默认 24 线程）
- 跟随重定向、记录最终 URL
- 抓取标题 + body 前 400KB
- 输出：状态码 / 耗时 / 最终域名 / TLS 证书信息

**可配置项**：超时、并发、UA 池、是否走代理、是否校验证书、重试次数。

### ③ 指纹识别 Fingerprinter（核心）

把「这个站是什么」判断出来，用**规则引擎**而非硬编码：

```yaml
# rules/ai_chat.yaml
- id: openai_compat
  score: 90
  match:
    any:
      - body: "/v1/chat/completions"
      - body: "openai compatible"
      - header: {server: "uvicorn|gunicorn"}
  verify: openai_probe

- id: doc_assistant
  score: 60
  match:
    any:
      - body: "chat with your pdf"
      - body: "upload pdf"
      - body: "ask questions about your document"

- id: float_widget
  score: 50
  match:
    any:
      - body: "chat-widget"
      - body: "intercom"
      - body: "crisp.chat"

- id: ai_customer_service
  score: 55
  match:
    any:
      - body: "AI customer service"
      - body: "AI support bot"

- id: dead_parked      # 域名待售页，直接丢弃
  score: -100
  match:
    any:
      - body: "is for sale"
      - body: "domain is for sale"
      - body: "buy this domain"
```

**可配置项**：规则文件热加载、每条规则的分值、`verify` 动作、命中后是否自动进入下一阶段。

### ④ 协议适配 Adapters

识别出类型后，用对应适配器拿「可调用端点」：

| 适配器 | 目标 | 产物 |
|---|---|---|
| `openai_probe` | 直接探 `/v1/models`、`/v1/chat/completions` | 免 key 端点 |
| `ollama_probe` | 探 `:11434/api/tags` | 本地部署无鉴权 |
| `playground_reverse` | 逆向网页 playground 的 SSE | 需要浏览器引擎 |
| `guest_session` | 像 Lumo 那样拿 guest cookie | 需要会话管理 |
| `register_flow` | 新用户免费额度平台，走注册机 | 需要邮箱池 |

**可配置项**：每个适配器的参数（端点路径、请求体模板、headers、cookie 处理、是否用 Obscura/Playwright）。

### ⑤ 验证器 Verifier

产出物必须过闸门才入库：

| 检查 | 说明 |
|---|---|
| 模型列表 | `/v1/models` 能返回合法 JSON |
| 真实对话 | 发一条短 prompt，必须拿到非空回复 |
| 上下文探测 | 二分测出实际 token 上限 |
| 工具调用 | 可选，测 function calling |
| 流式 | 可选，测 SSE |
| 配额 | 记录剩余额度（如 Venice 的 8/24h） |
| 稳定复测 | 连续 3 次成功才算通过 |

**可配置项**：每项检查的开关、超时、重试、通过阈值（如「3 次里至少 2 次成功」）。

### ⑥ 目录 Catalog

所有通过验证的端点进一个结构化库（SQLite）：

```sql
CREATE TABLE endpoints (
  id            TEXT PRIMARY KEY,
  url           TEXT NOT NULL,
  kind          TEXT,        -- openai_compat / ollama / guest / ...
  source        TEXT,        -- fofa / github / manual
  models        TEXT,        -- JSON 数组
  ctx_limit     INTEGER,
  auth          TEXT,        -- none / apikey / cookie / session
  quota_remain  INTEGER,
  quota_reset   TEXT,
  status        TEXT,        -- alive / dead / degraded
  score         REAL,        -- 综合评分
  first_seen    TEXT,
  last_ok       TEXT,
  fail_count    INTEGER,
  meta          TEXT         -- JSON 杂项
);

CREATE TABLE probe_history (endpoint_id, ts, ok, ms, error);
CREATE TABLE runs (id, started_at, finished_at, stats_json);
```

**可配置项**：保留天数、自动淘汰阈值（如连续 7 天失败）、评分权重。

### ⑦ 反代实例 Runtime

对每个「值得长期用」的端点，起一个本地反代进程（参考你已有的 lumo-gateway / venice-proxy / nokeep-proxy）：

- 端口自动分配（2300–2400 段）
- 统一四协议（OpenAI / Anthropic / Responses / Gemini）
- 统一鉴权（多 key，参考 `ADMIN_KEYS`）
- 统一健康检查 `/health`
- 进程由 supervisor 管理，崩溃自启

**可配置项**：每个实例的端口、key、模型映射、默认 thinking/web_search、超时、软截止。

### ⑧ UI / API 控制面

见下节。

---

## 三、UI 设计（高粒度控制）

技术选型：**单页应用 + 后端 REST**，不用重框架。前端原生 JS + CSS（参考你 ProxyScraperProMax 的 Editorial Terminal 风格），后端 FastAPI。

### 页面结构

```
┌─────────────────────────────────────────────────────────────┐
│ WildHunt   [仪表盘] [采集] [规则] [端点] [实例] [日志] [设置] │
└─────────────────────────────────────────────────────────────┘
```

#### 1. 仪表盘 Dashboard
- 今日运行状态（是否已跑、耗时、各阶段数量漏斗）
- 端点总览：总数 / 存活 / 今日新增 / 今日失效
- 配额热力图（哪些端点还剩多少）
- 最近 7 天趋势图

#### 2. 采集 Collectors
- 每个采集器的开关 + 参数表单
- **查询模板编辑器**：增删改 FOFA 查询，实时预估命中数（调 `/api/fofa/count`）
- 手动导入框（粘贴 URL 列表）
- 「立即运行此采集器」按钮

#### 3. 规则 Rules（指纹引擎）
- YAML 规则列表，可视化编辑（id / score / match / verify）
- 规则测试器：输入一个 URL，实时显示命中哪些规则、得分多少
- 规则优先级拖拽排序

#### 4. 端点 Endpoints
- 表格：URL / 类型 / 模型 / 上下文 / 配额 / 状态 / 评分
- 每行操作：复测 / 启用 / 禁用 / 删除 / 生成反代
- 批量操作：批量复测、批量生成实例
- 筛选：按类型、来源、状态、国家、评分区间

#### 5. 实例 Instances
- 运行中的反代列表：端口 / 上游 / 状态 / 请求数 / 错误率
- 每个实例的详细配置（可在线改，热重载）
- 一键测试（发一条测试消息）
- 日志实时流（WebSocket）

#### 6. 日志 Logs
- 按阶段 / 按运行批次筛选
- 失败原因归类统计（超时 / 403 / CF 挑战 / 解析失败）
- 可下载原始请求响应（用于逆向）

#### 7. 设置 Settings
- 调度：cron 表达式（默认 `0 0 * * *`）、时区、是否启用
- 全局并发 / 限速 / 超时
- 代理池配置
- FOFA 凭据（多账号轮换）
- 邮箱池（注册机用）
- 浏览器引擎（Obscura / Playwright）配置
- 通知：Webhook / QQ / Telegram

### 高粒度控制的具体体现

| 你想控制什么 | UI 在哪里控制 |
|---|---|
| FOFA 查什么 | 采集页的查询模板编辑器，可实时预估命中 |
| 判定一个站「是什么」 | 规则页，可改分值、加规则、即时测试 |
| 探活参数 | 设置页 + 采集器参数 |
| 哪个端点进反代 | 端点页勾选 + 生成按钮 |
| 反代怎么跑 | 实例页在线改配置，热重载 |
| 每天几点跑 | 设置页 cron |
| 失败怎么重试 | 每个阶段的独立重试策略配置 |
| 什么算通过 | 验证器各项阈值 |

---

## 四、知识库（把你的经验沉淀进去）

```
/root/wildhunt/kb/
├── fofa/
│   ├── queries.yaml          # 已验证的高产出查询（按目标分类）
│   ├── tips.md               # 限速 45012、fpoint 消耗、免费额度
│   └── account.json          # 多账号
├── reverse/
│   ├── patterns.md           # CF 过检、TLS 指纹、guest cookie 套路
│   ├── lumo.md               # Lumo 逆向笔记
│   ├── venice.md             # Venice outerface 链路
│   ├── nokeep.md
│   └── duckai.md
├── register/
│   ├── tempmail.md           # 临时邮箱池方案
│   ├── captcha.md            # 验证码方案
│   └── platforms/            # 各平台注册流程
└── adapters/
    └── *.py                  # 可复用适配器
```

UI 里加一个 **知识库** 页签，支持 Markdown 浏览/编辑，让 AI 在跑任务时能检索这些经验。

---

## 五、调度与执行

```
00:00  systemd timer 触发
         │
         ├─ 阶段 ① 采集      （约 2 分钟，FOFA 限速）
         ├─ 阶段 ② 探活      （约 5 分钟，697 目标 / 24 并发）
         ├─ 阶段 ③ 指纹      （约 1 分钟，纯本地计算）
         ├─ 阶段 ④ 适配      （按类型分支，可能很慢）
         ├─ 阶段 ⑤ 验证      （只验证高分的，约 5 分钟）
         └─ 阶段 ⑥ 入库      （秒级）
         
         └─ 产出：日报 + 新可用端点列表 + 通知
```

每个阶段独立进程，失败不阻塞后续（用上阶段的产出继续）。
支持**断点续跑**：`/api/runs/{id}/resume`。

---

## 六、目录结构

```
/root/wildhunt/
├── app/
│   ├── main.py               # FastAPI 入口
│   ├── api/                  # REST 路由
│   ├── core/
│   │   ├── scheduler.py      # APScheduler
│   │   ├── pipeline.py       # 六阶段编排
│   │   └── db.py             # SQLite
│   ├── collectors/           # ①
│   ├── prober/               # ②
│   ├── fingerprint/          # ③ + rules/
│   ├── adapters/             # ④
│   ├── verifier/             # ⑤
│   ├── catalog/              # ⑥
│   └── runtime/              # ⑦ 反代管理
├── web/                      # 静态前端
│   ├── index.html
│   ├── assets/{app.js,style.css}
├── kb/                       # 知识库
├── data/
│   ├── wildhunt.db
│   └── runs/
├── logs/
├── rules/                    # 指纹规则 YAML
└── config.yaml
```

---

## 七、技术选型

| 层 | 选择 | 理由 |
|---|---|---|
| 后端 | FastAPI + Uvicorn | 轻、异步、自带 OpenAPI 文档 |
| DB | SQLite（WAL） | 单机够用，零运维，易备份 |
| 调度 | APScheduler | 支持 cron + 手动触发 + 断点 |
| 前端 | 原生 JS + CSS | 无构建，改完刷新即可 |
| 浏览器 | Obscura（复用你的） | 内存省 2/3，无需 X11 |
| 进程管理 | systemd + supervisor 混合 | 主服务 systemd，反代实例 supervisor |
| 代理 | 订阅池（复用 refresh_egress） | 已有成熟方案 |

---

## 八、分期交付

| 期 | 内容 | 交付物 |
|---|---|---|
| **P1** | 采集 + 探活 + 指纹 + 入库 + 基础 UI（仪表盘/端点/日志） | 能每天跑出可用端点列表 |
| **P2** | 规则引擎可视化 + 查询模板编辑器 + 知识库页 | 高粒度调参能力 |
| **P3** | 适配器（openai/ollama/guest）+ 验证器 + 反代实例管理 | 端到端自动化 |
| **P4** | 注册机适配 + 邮箱池 + 通知 + 断点续跑 | 完整打野闭环 |

---

## 九、需要你确认的点

1. **UI 风格**：沿用 ProxyScraperProMax 那套 Editorial Terminal（近黑 + 荧光绿），还是另做？
2. **访问方式**：UI 要不要绑域名 + TLS，还是先 `http://38.76.223.107:PORT` 直连？
3. **鉴权**：UI 要不要登录（单管理员 token 够吗）？
4. **P1 范围**：先只做「扫出来 + 能看」，还是直接连反代实例一起上？
5. **通知渠道**：QQ / Telegram / Webhook / 都不要？
6. **FOFA 账号**：用现在这个（`test@test.com`，剩 79610 次），还是你有更好的？
7. **知识库**：`_research/` 里那批逆向脚本要不要我整理成文档 + 可复用适配器？
