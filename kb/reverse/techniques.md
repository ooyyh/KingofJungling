# 逆向技巧库

> 新发现的 API 模式/协议特征/绕法。

## ARTEX 工程模式移植（2026-12-08）

- **source**: https://github.com/BaaRai/ARTEX
- **stars**: 34400

**教训**: 研究 github.com/BaaRai/ARTEX（Go 自治渗透平台），移植了它的三个核心机制到 WildHunt：① llmpool 熔断器（冷却阶梯 1min/5min/30min + 确定性失败立即跳闸 + 状态持久化）② 流安全窗口（stream 已吐 chunk 就不再 failover，防重复输出）③ failloop 守卫（同工具同参数连续失败 3 次中止）+ 结果缓存

**下次**: 下次遇到多上游故障切换/Agent 死循环问题先查 kb/reverse/artex-lessons.md
- **count**: 1
- **first_seen**: 2026-12-08 15:24
- **last_seen**: 2026-12-08 15:24
- **fp**: `15051a56d8`

