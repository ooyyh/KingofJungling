# 逆向经验索引

服务器 `/root/_research/` 下已有的逆向脚本，逐个整理到这里。

## 已有脚本

| 目录 | 目标 | 协议 | 状态 |
|---|---|---|---|
| `/root/_research/duckai` | Duck.ai | 自建 SSE | 待整理 |
| `/root/_research/qwen` | Qwen Chat | 自建 SSE | 待整理 |
| `/root/_research/zai` | Z.ai (GLM) | 自建 SSE | 待整理 |
| `/root/_research/ernie` | 文心一言 | 自建 SSE | 待整理 |
| `/root/_research/nokeep` | nokeep | OpenAI 兼容 | 运行中 2231 |
| `/root/_research/gemini` | Gemini | 自建 | 待整理 |

## 逆向通用套路

1. **抓登录前后的请求**，对比 headers 差异（token / cookie / 设备指纹）
2. **找匿名会话接口**：多数站在首次访问时会下发一个 `guest_xxx` 或 `anon_token`
3. **找 SSE 流式格式**：`text/event-stream`，逐行 `data: {...}`
4. **找模型列表接口**：`/api/models`、`/api/config`、`/api/v1/models`
5. **试 `OPTIONS`**：看 CORS 是否放开，放开说明设计上允许跨域调用
6. **试空 Authorization**：`Bearer ` 或 `Bearer null` 有时能过
7. **试无 body 的 POST**：看错误信息泄露的 schema

## 常见鉴权类型

| 类型 | 特征 | 绕法 |
|---|---|---|
| 无鉴权 | 直接 200 | 直接用 |
| 匿名 token | 首次访问下发 cookie | 保持 session |
| 设备指纹 | header 带 `x-device-id` | 随机生成 |
| Cloudflare | 5xx + `cf-ray` | curl_cffi TLS 指纹伪装 |
| 签名 | header 带 `x-sign` | 逆向 JS 找签名函数 |
| Turnstile | 人机验证 | 需打码或 token 池 |

## 相关项目（本地）

- `E:\ZProject\register\CrackSum\lumo-worker` — Lumo 三协议网关
- `E:\ZProject\register\CrackSum\venice-proxy` — Venice 匿名反代（四协议 + 出口轮换）
- `E:\ZProject\register\CrackSum\register-master` — 通用邮箱验证注册引擎
