# ARTEX 借鉴清单（已研究，逐项落地）

> 来源: https://github.com/BaaRai/ARTEX (Go, 34.4k stars)
> 一句话: 自治渗透测试平台——planner 分解意图 / worker 执行真实工具 / 双图审计 / 证据链。
> 跟 WildHunt 的对应关系: 它打目标站打漏洞，我们打目标站拿 LLM 渠道，工程问题高度同构。

## 一、值得抄的六个设计

### 1. LLM 池熔断器（llmpool/health.go）★★★

ARTEX 的做法:
- 每个 profile 一条熔断状态: 连续失败计数 + trip 次数 + OpenUntil
- 冷却阶梯: 第 1 次跳闸 1 分钟, 第 2 次 5 分钟, 之后 30 分钟
- **确定性失败(402 欠费/401 坏 key)第 1 次就跳闸；瞬态失败(429/5xx)连续 3 次才跳**
- Registry 进程级共享: 一个任务发现某 profile 欠费, 所有任务立刻跳过它
- 状态持久化到 DB, 重启不丢

WildHunt 现状: 网关只有 quota_dead 单次冷却 10 分钟, 无阶梯, 无持久化。
→ **已落地**: gateway 熔断器 + 冷却阶梯 + 重启恢复。

### 2. 流安全窗口（llmpool/pool.go）★★★★

ARTEX 的铁律:
> "一个 member 只能在【还没吐出任何事件】之前被放弃。
> 一旦 text 或 tool_use 已经到达调用方, 把同样的请求重发给另一个模型
> 会重复输出并污染对话历史——所以流中失败原样上抛, 交给上层恢复。"

它还观察到: 402/401/429/5xx 全部发生在建连阶段(读 body 之前),
天然落在安全窗口内。

WildHunt 现状: 网关 stream 模式下 failover 会在收到 chunk 后继续试下一个上游,
**已经 chunk 出去的部分会重复**。→ **已落地**: emitted 标记。

### 3. 失败循环守卫（agent/failloop.go）+ 轮询循环守卫（antipoll.go）★★★

- failloop: 同一工具 + 同一输入 + 同样的错误, 连续 3 次 = 判定死循环,
  停止并上报"换方法或升级人工", 不再无脑重试
- antipoll: 识别"只读轮询 + sleep"死循环 (等一个永远不会变的结果),
  连续 3 次相同签名 → 报 ErrPollLoopDetected

WildHunt 现状: Agent 的 run_turn 有 max_steps 但没有同输入判重。
→ **已落地**: agent 工具调用指纹判重。

### 4. 上下文遥测（llmrec/context_telemetry.go）★★

每次 LLM 调用记一行: 工具数/消息数/系统静态字节/系统动态字节/
用户字节/助手字节/工具结果字节——**只记大小不记内容**。
用来回答"上下文为什么这么大"。

WildHunt 现状: 无。QQ-Agent 长会话会悄悄膨胀。
→ **已落地**: agent 会话遥测 + 超限自动压缩。

### 5. 费用归因双通道（llmrec WithTaskID/WithWorker）★★

每次调用带 (task_id, worker) 标签, usage 台账能按 lane 拆分:
哪个任务花了多少、planner vs worker 各花多少。

WildHunt 现状: 网关只按 upstream 记。
→ **已落地**: 网关 usage 加 lane(session) 维度。

### 6. 噪音治理 / 限速画像（noise_profile.go）★★

quiet/balanced/aggressive 三档, 生成"代码拥有的"限速指令块注入提示,
并且**平台侧自己也 pacing**(不只靠模型自觉)。
429/503 主动退避, "永远不为赶 deadline 提速"。

WildHunt 现状: FOFA 有 qps 限制但探活没有全局画像。
→ 已有 probe.concurrency; 后续可加 quiet/balanced/aggressive 预设。

## 二、顺手记的工程细节

- 熔断恢复: Pass(成功)清零失败计数, 但 trip 数不清零(进下一档冷却)
- 渠道状态重启恢复: persist(id, state) / forget(id) 钩子, 持锁调用
- notify 层是无状态叶子包: 凭据走 cfg 参数, 不许缓存成字段(可并发共享)
- 每 skill 一个 SKILL.md: name/description frontmatter + 边界表(允许/禁止)
- budget 分层: task → intent → planner round, 子预算 = min(自身, 父剩余-保留)
- wrap-up 保留量: max(5% tokens, 20000) / max(2 turns)——超预算也要留钱写结论
