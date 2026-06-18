# Milestone：Capability / Runtime 第一阶段收束

## 文档目的

这份文档用于给当前阶段做一个明确收口。

目标不是重复架构文档，而是回答这几个问题：

- 这一阶段最初想解决什么问题
- 到现在为止已经完成了什么
- 哪些边界已经收敛清楚
- 还有哪些问题故意留到下一阶段
- 下一阶段最适合从哪里继续推进

## 本阶段目标

这一阶段的核心目标可以概括为三件事：

1. 从“一个大 prompt + 一条大流程”演进成有层次的 Agent 结构
2. 把项目内部能力边界拆清楚，但先不急着做平台级 Skill
3. 逐步减少生成阶段的职责，让理解、生成、审核、任务联动各归其位

用一句话概括：

这一阶段不是要把项目做成通用 Agent 平台，而是要把当前本地 WeCom Agent 的内部结构收敛到一个足够清晰、可继续演进的中间态。

## 本阶段起点

在本阶段开始前，项目虽然主链路已经能跑，但还存在这些典型问题：

- 抓消息、理解消息、生成回复、任务判断耦合较重
- 上下文一次性全量预取，token 成本偏高
- 任务联动语义既在生成阶段、又在 runtime 中零散处理
- “skill” 概念和平台级 Skill 混用，容易误导后续设计

## 本阶段已经完成的内容

### 1. 上下文治理从全量预取演进为按需补充

已经完成：

- 基础上下文先构建
- `ContextPlanningCapability` 判断是否需要更多工具结果
- 仅在需要时补充：
  - `conversation_history_lookup`
  - `conversation_summary_lookup`
  - `task_lookup`
  - `unread_message_lookup`

这意味着：

- token 浪费开始下降
- `tool_results` 不再默认全量注入
- “上下文治理”已经成为一个独立问题，而不是附属细节

### 2. “内部 capability” 命名已经稳定

已经明确区分：

- `Capability`
  - 项目内部业务能力拆分
- 平台级 `Skill`
  - 类似 Codex 风格的目录化能力包

当前代码已统一使用：

- `ContextPlanningCapability`
- `ConversationUnderstandingCapability`
- `ReplyGenerationCapability`
- `ReplyReviewCapability`
- `TaskLinkageCapability`

这一步非常关键，因为它避免了后续在“平台级 Skill”话题上产生歧义。

### 3. 理解层已经从生成层中独立出来

已经完成：

- 新增 `ConversationUnderstandingResult`
- 新增 `ConversationUnderstandingCapability`
- 新增单独的理解 prompt
- 生成阶段开始显式接收 `conversation_understanding`

现在链路已经不是：

- 原始消息 -> 直接生成回复

而是：

- 原始消息 -> 会话理解 -> 回复生成

这一步意味着：

- “理解”和“生成”已经不是一个完全混在一起的大 prompt
- 后续可以继续沿着这个边界做更细的 plan/tool calling 演进

### 4. 生成阶段开始受理解结果约束

已经完成：

- 生成结果默认继承理解结果
- 如果生成层覆盖理解层的 `intent` 或 `decision_type`
- 必须给出 `understanding_override_reason`
- trace 中记录：
  - `alignment`
  - `override_reason`

这意味着：

- 理解层开始成为默认主来源
- 生成层不再拥有“天然最高优先级”
- 后续联调时可以直接观察谁在主导最终判断

### 5. 任务联动开始从生成阶段外移

已经完成：

- 生成 prompt 被收紧为“回复草稿 + 最小必要任务线索”
- `TaskLinkageCapability` 开始做任务语义补全
- 它会补：
  - `tool_input.title`
  - `tool_input.priority`
  - `task_update.title`
  - `task_update.priority`
- runtime 执行时使用 capability 归一化后的任务动作

这意味着：

- 任务标题/优先级不再完全依赖生成阶段一次性给全
- 任务联动层开始拥有真正的“任务动作整理权”

### 6. 任务联动有了最终裁决点

已经完成：

- 如果当前理解/决策已经收敛为 `no_action`
- `TaskLinkageCapability` 会在执行前硬性清空任务动作

这意味着：

- 任务联动的最终执行门槛已经收归任务联动层
- runtime 不再盲目相信生成阶段残留的 task 草案

## 本阶段收敛后的结构

当前可以用如下链路来描述系统：

```text
Platform Runtime
  ↓
Platform Adapter
  ↓
事实层 / Store
  ↓
ConversationContextService
  ↓
ContextPlanningCapability
  ↓
按需工具补充
  ↓
ConversationUnderstandingCapability
  ↓
ReplyGenerationCapability
  ↓
ReplyReviewCapability
  ↓
TaskLinkageCapability
  ↓
Runtime / Orchestrator
```

这是当前阶段最重要的成果。

因为它说明项目已经从“脚本式流程”进入了“有层次、有边界的 Agent 应用结构”。

## 本阶段已经明确的边界

### 边界 1：平台能力 vs Agent 能力

平台层负责：

- 打开未读
- 抓消息
- 发送消息
- guard / 前台控制

Agent 层负责：

- 理解
- 生成
- 审核
- 任务联动

### 边界 2：tool vs capability

tool 更像：

- 查询或动作函数

capability 更像：

- 围绕某个目标的一段内部业务能力

### 边界 3：理解层 vs 生成层

理解层负责：

- 消息意图
- 是否需要回复
- 是否需要任务联动
- 建议决策倾向

生成层负责：

- 基于理解结果生成回复草稿
- 在必要时给出最小任务语义线索

### 边界 4：任务联动层 vs runtime

任务联动层负责：

- 判断是否允许任务副作用
- 补全任务字段
- 决定最终任务动作形态

runtime 负责：

- 真实执行写库
- 真实发送消息
- 更新 cursor / processed

## 本阶段刻意没有做的事

有些事情不是没想到，而是故意留到下一阶段：

### 1. 没有做平台级 Skill 封装

原因：

- 当前还处于内部能力收敛阶段
- 如果太早做平台级 Skill，容易做出一堆目录壳子

### 2. 没有做真正的多轮动态 tool calling runtime

原因：

- 当前只做到了“基础上下文 + 按需补充”的半动态模式
- 这已经足够支撑当前业务，也足够支撑学习

### 3. 没有彻底移除生成阶段中的任务字段

原因：

- 当前选择的是渐进式收敛
- 先把任务字段从“主责任”降为“草案线索”
- 再逐步收归任务联动层

## 当前残留问题

虽然这一阶段基本闭合，但还残留这些问题：

### 1. `AgentService.plan_reply()` 仍然输出完整任务结构

现状：

- `task_tool_call`
- `task_update`

仍然来自生成阶段。

虽然任务联动层已经开始补全和裁决，但生成阶段还没完全降成“只给最小线索”。

### 2. runtime 仍然偏厚

当前 `Orchestrator` 仍承担较多责任：

- 平台交互
- 增量判断
- context 构建触发
- agent 调用
- 发送
- 回写

它虽然已经比之前清楚，但仍然偏像“总控脚本”。

### 3. capability 仍是项目内抽象，不是平台级可复用包

这是当前阶段允许保留的状态，但也意味着：

- 还没有进入真正的 Skill 产品化阶段

## 阶段性结论

可以明确给这一阶段下结论：

### 这一阶段已经基本完成

原因不是“所有问题都解决了”，而是：

- 目标已经达到
- 主要边界已经清楚
- 再继续深挖会开始进入下一阶段议题

也就是说，现在继续在这一阶段里局部优化，收益会越来越低。

更合理的做法是：

- 给这一阶段正式收口
- 明确进入下一阶段

## 下一阶段候选方向

下一阶段最自然的方向有两个。

### 方向 A：平台级 Skill 化准备

问题会转向：

- 哪些 capability 未来应该升格成平台级 Skill
- 哪些永远只是 tool
- 哪些永远属于 runtime / infra

适合的前提：

- 你想开始为“真正的平台级 Skill”做设计准备

### 方向 B：更标准的多轮 tool calling / runtime 演进

问题会转向：

- 某些 capability 是否需要多轮动态调用 tool
- 如何从“半动态按需补充”演进到更通用的 runtime

适合的前提：

- 你想继续深入 Agent runtime 机制本身

## 建议的切换方式

最稳的切换方式不是立刻大改，而是：

1. 把这一阶段文档化收口
2. 明确下一阶段主目标
3. 只围绕下一阶段目标改，不再混入上一阶段的遗留微调

这份文档就是第 1 步。
