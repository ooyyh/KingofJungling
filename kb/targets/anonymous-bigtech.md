# 已确认免注册 / 匿名可用的 AI 入口

## 一、Lumo 型（隐私公司背书 + 匿名免注册 + 无日志）

| 平台 | 地址 | 匿名方式 | 背书 | 备注 |
|---|---|---|---|---|
| Lumo | lumo.proton.me | 直接对话 | Proton | 开源客户端，E2E 加密，无日志 |
| Duck.ai | duck.ai | 直接对话 | DuckDuckGo | 最接近 Lumo，匿名不追踪 |
| Brave Leo | brave.com/leo | 直接对话 | Brave | 浏览器内置，匿名 |
| Venice AI | venice.ai | 直接对话 | Venice | 隐私优先，无日志 |
| Kagi Assistant | kagi.com | 需账号 | Kagi | 付费，隐私好 |

## 二、大厂免注册（可直聊，有年龄门/限流）

| 平台 | 地址 | 门禁 | 备注 |
|---|---|---|---|
| ChatGPT | chatgpt.com | 无 | 免登录可用基础模型 |
| Gemini | gemini.google.com | 无 | 免登录可用 |
| Grok | grok.com | 无 | 免登录可用 |
| Qwen Chat | chat.qwen.ai | 填年龄 | 免注册 |
| Ernie | yiyan.baidu.com | 无 | 部分功能免登录 |
| Z.ai | chat.z.ai | 可跳过 | GLM 官方 |
| MiniMax | hailuoai.com | 无 | 部分模型免登录 |
| DeepSeek | chat.deepseek.com | 需注册 | 免费但需账号 |
| Kimi | kimi.com | 需注册 | 免费但需账号 |

## 三、需注册（注册机目标）

DeepSeek / Kimi / Claude / Copilot / Meta AI / 腾讯元宝 / HuggingChat / 豆包 / Perplexity

## 四、自建站（FOFA 可扫到的真匿名端点）

| 类型 | 说明 |
|---|---|
| Ollama 裸奔 | `/api/tags` 直接返回模型列表，`/api/chat` 可直接对话 |
| Open WebUI | 默认开放注册，部分免登录 |
| OmniRoute | 多供应商网关，部分节点 `/v1/models` 免鉴权 |
| One API / New API | 分发面板，弱口令或免鉴权节点 |
| Dify / FastGPT | 应用层，部分公开应用可直接用 |

## 判定要点

- **能列出模型** = 强信号（`/v1/models` 或 `/api/tags` 返回非空）
- **能真发一次对话并收到非空回复** = 可用
- **只返回 401/403** = 需鉴权，只入库不验证
