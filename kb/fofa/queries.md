# FOFA 查询经验

## 有效语法

```fofa
# 找 OpenAI 兼容端点
body="/v1/chat/completions"
body="/v1/models" && status_code="200"
body="openai-compatible"

# 找 Ollama 裸奔
body="Ollama is running"
body="/api/tags" && body="/api/generate"
title="Ollama"

# 找自建面板
body="OmniRoute"
body="one-api" || body="new-api"
body="open-webui" || body="lobe-chat" || body="librechat"
body="dify" || body="fastgpt"

# 找文档助手
body="chat with your pdf"
body="chat with your documents"

# 找匿名入口
body="continue as guest"
body="no signup required"
```

## 踩坑记录

| 问题 | 原因 | 解决 |
|---|---|---|
| `45012 请求速度过快` | qps 超限 | 限速 ≤1 qps，遇错退避 2s 起 |
| 大量 name.ai 待售页 | 域名待售页也会出现 chat 关键词 | 指纹加负分规则 `dead_parked` |
| 扫不到大厂 | duck.ai/lumo 在正规 CDN 后，FOFA 只扫到 IP 直连 | 大厂走人工清单 |
| 空结果误判 | `size` 字段是命中总数，不是本页数 | 用 `size` 判断总量，`results` 判断本页 |
| 免费账号额度 | 每页 100 条消耗 1 次 | `max_pages` 控制，别贪 |

## 查询字段

```
host,ip,port,protocol,title,server,country_name,domain
```

## 高价值组合

```fofa
# 最强：明确接口 + 200
body="/v1/chat/completions" && body="/v1/models" && status_code="200"

# 次强：网关面板
body="OmniRoute" && body="AI Gateway"

# Ollama 裸奔
body="Ollama is running" && status_code="200"
```
