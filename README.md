# KingofJungling · WildHunt

每天 00:00 自动用 FOFA 打野的 AI 端点猎手平台。

采集 → 探活 → 指纹 → 适配 → 验证 → 入库 → 反代实例 → 注册机

## 部署

```bash
ssh root@38.76.223.107
cd /opt/wildhunt
systemctl status wildhunt
```

Web UI：`http://38.76.223.107:8080`
鉴权：`admin:727828mkW!`（token = `727828mkW!`）

## 架构

```
① 采集 ──→ ② 探活 ──→ ③ 指纹 ──→ ④ 适配 ──→ ⑤ 验证 ──→ ⑥ 入库
   ↑                                                       ↓
   └────────── ⑦ 反代实例 ←─────────────────────────────────┘
                          ⑧ 注册机
                          ⑨ UI 控制面
```

| 阶段 | 文件 | 干什么 |
|---|---|---|
| ① 采集 | `app/collectors.py` | FOFA 多查询 + 手工导入，qps 限速、多账号轮换 |
| ② 探活 | `app/prober.py` | 并发 HTTP 探测，抓标题/body/headers/TLS |
| ③ 指纹 | `app/fingerprint.py` + `rules/*.yaml` | YAML 规则打分归类，负分规则丢弃噪音 |
| ④ 适配 | `app/adapters.py` | OpenAI / Ollama 双协议自动识别 |
| ⑤ 验证 | `app/adapters.py` | 真发一次对话，收到非空回复才算通过 |
| ⑥ 入库 | `app/db.py` | SQLite(WAL)，去重、失败计数、评分 |
| ⑦ 反代实例 | `app/instances.py` + `proxy/` | 端点 → 你自己的 OpenAI/Anthropic/Gemini API |
| ⑧ 注册机 | `app/registrar.py` + `app/mailpool.py` | 邮箱池 + 打码 + Playwright 自动建号 |
| ⑨ UI | `web/` | 原生 JS，无构建 |

## UI 页签

| 页签 | 功能 |
|---|---|
| 仪表盘 | 今日漏斗、类型分布、国家分布、最近运行 |
| 采集 | FOFA 查询模板 + 实时预估命中数、手工 URL 导入 |
| 指纹规则 | YAML 编辑器（热重载）+ 即时测试 |
| 知识库 | `kb/` 浏览编辑（逆向/FOFA/注册机/目标清单） |
| 端点 | 筛选 + 多选批量（复测/反代/启停/删除）+ 对话测试 |
| 反代实例 | 起停/日志/调用方式 |
| 注册机 | 队列 + 配方编辑 + 邮箱池测试 |
| 打码槽 | 6 个通道配置 + 连通性测试 + 人工队列 |
| 日志 | 按阶段/级别筛选 |
| 设置 | cron、探活参数、通知策略、原始 YAML |

## 目录

```
wildhunt/
├── app/
│   ├── main.py            FastAPI 全部 API
│   ├── config.py          YAML 配置加载/热重载
│   ├── db.py              SQLite schema + 帮助函数
│   ├── pipeline.py        六阶段编排 + 自动起反代
│   ├── collectors.py      FOFA / 手工
│   ├── prober.py          并发探活
│   ├── fingerprint.py     规则引擎
│   ├── adapters.py        OpenAI / Ollama 适配 + 验证
│   ├── instances.py       反代实例管理
│   ├── mailpool.py        邮箱池 (mail.tm / 1secmail / temp.tf)
│   ├── captcha.py         打码工具槽 (6 通道)
│   └── registrar.py       注册机 + 配方引擎
├── proxy/
│   └── one_endpoint_proxy.py   单端点反代（4 协议）
├── rules/                 指纹规则
├── recipes/               注册配方
├── kb/                    知识库
├── web/                   UI
└── config.yaml            全部配置
```

## 反代实例用法

扫到可用端点后（或手动点「反代」），会起一个本地进程：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://38.76.223.107:2300/v1",
    api_key="727828mkW!",
)
r = client.chat.completions.create(
    model="gemma3:4b",
    messages=[{"role": "user", "content": "hi"}],
)
```

支持的协议：
- OpenAI：`/v1/models` `/v1/chat/completions`（含 stream）
- Anthropic：`/v1/messages`
- Gemini：`/v1beta/models/{model}:generateContent`

## 注册机

配方 YAML 驱动，不用改代码：

```yaml
site: "https://example.com"
match_hosts: ["example.com"]
steps:
  - goto: "/signup"
  - fill: {selector: "input[name=email]", value: "{{email}}"}
  - fill: {selector: "input[name=password]", value: "{{password}}"}
  - click: "button[type=submit]"
  - wait_email: {timeout: 150}
  - fill: {selector: "input[name=code]", value: "{{code}}"}
  - click: "button[type=submit]"
  - capture:
      key: {selector: ".api-key", attr: "text"}
verify:
  url: "https://example.com/v1/models"
  auth: {type: "bearer", value: "{{key}}"}
```

步骤类型：`goto` `fill` `click` `press` `wait` `wait_selector` `wait_email`
`captcha` `capture` `http` `sleep`

## 打码工具槽

统一接口，填 key 即生效：

| 通道 | 配置项 |
|---|---|
| manual | 截图落 `data/captcha/`，UI 输入 |
| yescaptcha | `captcha.yescaptcha.client_key` |
| capsolver | `captcha.capsolver.api_key` |
| 2captcha | `captcha.2captcha.api_key` |
| anticaptcha | `captcha.anticaptcha.api_key` |
| custom | `captcha.custom.url` + 字段映射 |

支持类型：图片、Turnstile、reCAPTCHA v2、hCaptcha。

## 邮箱池

| 通道 | 说明 |
|---|---|
| 1secmail | 免注册，直接开箱 |
| mail.tm | 免注册，API 建号 |
| temp.tf | 自建 CF 临时邮箱，需填 `base_url` |

## 配置

全部在 `config.yaml`，UI 里也能改。关键项：

```yaml
schedule:
  cron: "0 0 * * *"        # 每天 00:00
  timezone: "Asia/Shanghai"

runtime:
  auto_start_new: true     # 扫到可用端点自动起反代
  max_instances: 20
  port_range: [2300, 2400]
```

## 定时

systemd `wildhunt.service` 常驻，APScheduler 内部 cron 触发，不依赖系统 crontab。

```bash
systemctl restart wildhunt
journalctl -u wildhunt -f
tail -f /opt/wildhunt/logs/service.log
```

## 已知限制

- FOFA 只扫得到自建站/直连 IP，大厂（duck.ai、lumo）在正规 CDN 后扫不到，走人工清单 `kb/targets/`
- 部分端点有 Cloudflare 或 Turnstile，需要配打码通道
- 注册机需要目标站有可自动化的注册流程，纯人机验证站需要配打码
