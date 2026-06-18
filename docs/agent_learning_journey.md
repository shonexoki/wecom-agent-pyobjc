# 从 0 到 1 学习 AI Agent：以本项目的真实迭代为例

## 这份文档的目的

这不是一份“教科书式”的 AI Agent 教程，而是一份基于本项目真实演进过程整理出来的学习文档。

它的目标是帮助 0 基础读者理解：

- 什么是 AI Agent
- AI Agent 和普通“调一次 LLM”有什么区别
- 一个能跑起来的 Agent 项目，通常是怎么一步步长出来的
- 为什么项目会从“脚本”逐渐演进成“平台 + 上下文 + Agent + Tool + Capability/Runtime”的结构

后续每一轮重要迭代，都应该继续更新到这份文档里。这样项目完成后，不只是留下代码，也能留下完整的学习路径和设计复盘。

## 先建立最小认知

### 1. 什么是 LLM 应用

最简单的 LLM 应用是：

1. 拼 prompt
2. 调模型
3. 拿结果

例如：

- 输入一段用户消息
- 让模型帮你生成回复

这种系统已经能工作，但通常还不能叫“完整 Agent”。

### 2. 什么是 AI Agent

可以先用一个工程化的角度理解：

AI Agent = 大模型 + 上下文 + 决策流程 + 工具能力 + 状态管理

它比“单次调模型”多出来的关键能力通常包括：

- 理解当前任务处于什么阶段
- 知道之前发生过什么
- 能在需要时查询额外信息
- 能调用工具执行动作
- 能对自己的输出进行审核或重试

### 3. 为什么这个项目适合学习 Agent

因为这个项目天然包含了一个较完整的 Agent 闭环：

- 从外部世界接收消息
- 判断消息是否需要处理
- 查询历史上下文
- 生成回复
- 审核回复
- 决定是否真的发送
- 需要时联动任务清单

这比只做“问答机器人”更接近真实世界的 Agent。

## 本项目的学习路径

下面不是抽象理论，而是本项目已经走过的真实演进路径。

### 阶段 1：先把“输入”和“输出”打通

最早期最重要的不是 Agent，而是“让系统能碰到真实世界”。

在这个项目里，真实世界就是企业微信桌面端 UI。

这一阶段解决的问题是：

- 如何定位企业微信窗口
- 如何切换到未读列表
- 如何打开一个会话
- 如何抓取右侧消息
- 如何找到输入框
- 如何触发发送

这一阶段的本质是：先把系统变成一个可用的自动化工具。

如果这一步做不稳，后面所有 Agent 逻辑都只是空中楼阁。

### 阶段 2：从“抓到消息”变成“识别新增消息”

抓到整段消息并不等于知道“本轮真正新增的未读消息”。

所以项目继续演进出：

- 已处理消息指纹
- 会话级游标
- 我方消息锚点
- 重复消息过滤

这是学习 Agent 时非常关键的一点：

Agent 不是只会“想”，还必须先有一层稳定的事实管理。

如果事实层混乱，模型再强也会建立在错误输入之上。

### 阶段 3：从“自动回复脚本”变成“有决策的 LLM 流程”

在消息抓取基本稳定后，系统开始接入 LLM。

一开始最自然的想法通常是：

- 给模型一段消息
- 让模型直接生成回复

但很快就会发现，这还不够。

因为真实消息处理会遇到：

- 有些消息根本不该自动回
- 有些消息应该只生成草稿
- 有些消息虽然能回，但涉及事实风险
- 有些消息需要进入任务清单

所以项目继续演进出：

- 意图判断
- 回复生成
- 回复审核
- 自动发送与草稿模式区分

这一步说明了一个重要学习点：

真正的 Agent 不是“模型会说话”，而是“系统能做决策”。

### 阶段 4：从单次生成，演进为生成 + 审核 + 重试闭环

这一步是项目进入 Agent 形态的关键里程碑。

当前已经具备：

- 主生成器：负责输出回复和任务判断
- 审核器：负责判断是否安全、是否需要修订
- LangGraph：负责把生成、审核、重试串成闭环

这说明什么叫“Agent 不只是一次 prompt”：

- 第一轮生成未必可靠
- 审核器可以发现风险
- 风险说明会回灌给生成器
- 生成器再试一轮

这就是典型的 Agent 闭环思路。

### 阶段 5：引入长期记忆和结构化上下文

当项目只看“当前最后一条消息”时，回复质量会很不稳定。

因为很多消息都依赖上下文：

- 之前在聊什么
- 当前主题是什么
- 我方是否刚回复过
- 是否已经有人类介入

于是项目演进出了 `ConversationContext`，把这些内容统一结构化：

- `new_messages`
- `recent_messages`
- `recent_inbound_messages`
- `recent_self_messages`
- `recent_ai_messages`
- `recent_manual_self_messages`
- `active_topic_summary`
- `related_topic_summaries`
- `latest_cursor`
- `policy`

这一步体现了学习 Agent 的另一个核心：

Agent 的效果，往往取决于上下文设计，而不只是 prompt 文案。

### 阶段 6：从“只有回复”演进为“回复 + 任务联动”

真实工作沟通里，不是所有消息都只需要一句回复。

很多消息实际上代表：

- 新的工作安排
- 对已有任务的进度追问
- 需要人工后续跟进

于是项目演进出了任务联动能力：

- 任务创建
- 任务更新
- 任务查询
- 与对话意图结合

这一步说明：

Agent 开始不仅是在“回答消息”，而是在“参与工作流”。

### 阶段 7：引入 tool 的概念

当上下文和任务越来越多后，单纯把所有信息一次性塞给模型会出现两个问题：

- token 浪费
- 无关信息噪音太大

于是项目开始引入 tool 语义。

当前已经有的 tool 雏形包括：

- `conversation_history_lookup`
- `conversation_summary_lookup`
- `task_lookup`
- `unread_message_lookup`
- `task_create`
- `task_update`

这里要理解两个层次：

1. 读取型 tool
- 查询历史
- 查询摘要
- 查询任务
- 查询未读

2. 执行型 tool
- 创建任务
- 更新任务
- 发送消息

这一步对应了 Agent 学习中的重要主题：

模型不应该知道所有东西，而应该在需要时去获取。

### 阶段 8：从全量预取，演进为按需补充上下文

项目一开始是把很多信息直接预取给主 Agent。

后来发现，这种方式虽然稳定，但会浪费 token。

于是继续演进出：

- 先给小的基础上下文
- 再用 `ContextPlannerService` 判断是否需要更多信息
- 如果需要，再按需补充读取型 tool 的结果

这一步很适合拿来理解“tool calling 的中间形态”：

- 当前已经不是纯预取
- 也还不是完全自由的多轮动态 tool calling
- 而是系统主导的一种半动态调用方式

这是一个非常典型、也非常适合学习的过渡阶段。

## 学习 AI Agent 时，最容易混淆的几个概念

### 1. Prompt 不是 Agent

一个很强的 prompt，只能说明你把“单次调用模型”写得更好了。

只有当系统开始具备：

- 状态
- 上下文管理
- 工具
- 决策流程
- 重试机制

它才逐步具备 Agent 的形态。

### 2. Tool 不等于 Skill

当前建议这样区分：

- Tool：更原子的能力，像函数
- 平台级 Skill：更完整的目录化能力单元，通常带 `SKILL.md`、脚本、说明等

例如：

- `task_lookup` 是 tool
- Codex 里的某个可安装 Skill 属于平台级 Skill

### 3. Skill 不等于 Runtime

平台级 Skill 是“给 agent runtime 提供的一组可复用能力包”。

Runtime 是“怎么运行、怎么编排、怎么循环调用”。

这也是为什么项目当前既要讨论：

- 怎么拆内部 capability
- 也要讨论 tool calling 的运行方式

### 4. 不是越早上复杂框架越好

学习 Agent 时，一个常见误区是：

- 太早追求通用框架
- 太早追求完全动态
- 太早追求高度抽象

但真实工程里，更稳妥的路径通常是：

1. 先把真实输入输出打通
2. 再把事实层稳定下来
3. 再引入 Agent 决策
4. 再引入 tool
5. 最后再抽内部 capability 和 runtime

本项目的迭代正好体现了这条路径。

## 当前项目里，可以怎样理解内部 capability

按目前的代码能力，已经能隐约看出 4 类内部 capability：

### 1. Context Planning Capability

作用：

- 判断基础上下文够不够
- 决定要不要补查 tool

当前对应：

- `ContextPlannerService`

### 2. Conversation Understanding Capability

作用：

- 先理解新增消息的主要意图
- 判断当前是否应该回复
- 判断是否涉及任务联动
- 为后续回复生成提供中间理解结果

这一层的重要意义是：

- 让“理解”和“生成”不再完全混在一个 prompt 里
- 后续更容易继续拆出 plan / tool calling / task linkage
- 让生成阶段更多是“基于理解结果生成”，而不是每次从零重新发散

当前对应：

- `AgentService.understand_conversation()`

### 3. Reply Generation Capability

作用：

- 基于上下文和理解结果生成回复草稿
- 给出任务语义草案

当前这一层已经开始依赖 `conversation_understanding` 中间结果：

- 如果理解层认为 `should_reply=false`，生成层应更倾向于 `no_action`
- 如果理解层认为 `needs_task_linkage=false`，生成层不应轻易触发任务联动
- 生成结果现在默认继承理解结果；如果生成阶段发生偏离，系统会记录：
  - `aligned`
  - `decision_overridden`
  - `intent_overridden`
  - `intent_and_decision_overridden`
- 如果发生偏离，还会要求生成阶段给出 `understanding_override_reason`

这一步的意义是：

- 让“理解层”和“生成层”之间的主次关系更清楚
- 后续做真实联调时，可以直接从 trace 里看出到底是谁在主导决策

当前对应：

- `AgentService`

### 4. Reply Review Capability

作用：

- 对回复做风险审核
- 给出 approve / revise / human_required / reject

当前对应：

- `ReplyReviewService`

### 5. Task Linkage Capability

作用：

- 判断是否需要新建/更新任务
- 将任务语义转成系统可执行的动作

继续往前演进后，它开始承担更多“任务语义补全”职责，例如：

- 如果生成阶段没有把任务标题补全完整，优先从理解结果继承
- 如果生成阶段没有给出优先级，优先使用理解层给出的建议优先级
- 让 runtime 看到的是一份更完整、归一化后的任务动作

同时，系统会记录哪些字段是任务联动模块补上的，例如：

- `tool_input.title`
- `tool_input.priority`
- `task_update.title`
- `task_update.priority`

这样后续真实联调时，可以直接区分：

- 哪些信息是生成阶段原本给出的
- 哪些信息是任务联动模块后补的
- 如果最终理解/决策已经收敛为 `no_action`，任务联动模块会在执行前硬性清空任务动作

当前对应：

- `task_tool_call`
- `Orchestrator` 中的任务执行逻辑

当前这些 capability 还没有完全收敛成统一 runtime，但业务边界已经开始明确。

继续往前演进后，`TaskLinkageCapability` 不再只是“名字上独立”，而开始真正承担一层职责：

- 判断当前决策是否允许触发任务副作用
- 判断应该走 `task_tool_call` 还是兼容 `task_update`
- 把“任务语义判断”和“写库执行”拆开

这一步是学习 Agent 时很关键的工程意识：

- capability 负责判断
- runtime 负责执行副作用

不要让 LLM 或 runtime 同时混做这两件事。

这里要特别区分两层概念：

- 当前代码里的 `Capability`：项目内部的业务能力拆分
- 平台级 `Skill`：像 Codex 那样按目录规范组织、可被 runtime 发现和复用的能力包

当前项目还没有开始产出那种平台级 Skill。

## 概念对比与映射

这一节专门用来解决“概念看起来都像，但其实层级不同”的问题。

### 表 1：几个常见概念的对比

| 概念 | 更像什么 | 主要职责 | 是否直接做副作用 | 在当前项目中的例子 |
| --- | --- | --- | --- | --- |
| `LLM` | 推理核心 | 理解、生成、判断 | 否 | `AgentService` / `ReplyReviewService` 背后的模型调用 |
| `Tool` | 函数 | 查询信息或执行具体动作 | 可以，但要受 runtime 托管 | `task_lookup`、`task_create`、`wecom_send_reply` |
| `Capability` | 项目内部业务能力单元 | 围绕某一类业务目标做判断或处理 | 原则上不直接执行副作用 | `ContextPlanningCapability`、`TaskLinkageCapability` |
| 平台级 `Skill` | 目录化能力包 | 给通用 agent runtime 提供可复用能力 | 由平台 runtime 决定 | Codex 风格的 `SKILL.md + scripts/` |
| `Plan` | 步骤设计 | 决定为了完成目标，先做什么后做什么 | 否 | “先抓消息，再补上下文，再生成，再审核，再发送” |
| `Runtime` | 调度器 | 驱动整个 plan、管理状态、控制副作用 | 是 | 当前项目里的 `Orchestrator` / `LangGraph` 闭环 |

### 表 2：当前项目与 Hermes 风格的概念映射

| 维度 | 当前项目 | 如果按 Hermes 风格理解 |
| --- | --- | --- |
| 输入输出 | 企业微信 UI 自动化 + 本地发送 | Hermes runtime 调用你的 WeCom tools |
| 上下文 | `ConversationContext` | Hermes memory + 业务侧上下文拼装 |
| 内部能力 | `Capability` | 可以被 Hermes 编排成 workflow / skill |
| 工具 | 查询历史、任务、未读，发送消息 | Hermes 可调用 tools |
| 调度 | `Orchestrator` + `LangGraph` | Hermes runtime / planner |
| 任务联动 | `TaskLinkageCapability` + runtime 执行 | Hermes 先判断，再调用任务 tools |

### 表 3：什么更适合当 tool，什么更适合当 capability 或 workflow

| 需求 | 更适合的形态 | 原因 |
| --- | --- | --- |
| 抓当前会话消息 | Tool | 是一个明确输入输出的具体动作 |
| 发送消息 | Tool | 是一个明确副作用动作 |
| 查任务 | Tool | 是一个查询动作 |
| 创建任务 | Tool | 是一个写入动作 |
| 判断当前消息是否要回复 | Capability / workflow | 需要结合上下文做推理 |
| 审核回复是否安全 | Capability / workflow | 需要规则与上下文综合判断 |
| 处理一条未读消息的完整流程 | Capability / workflow / 平台级 Skill | 本质是一段目标导向流程，不是单个动作 |

## 概念映射图

### 图 1：当前项目里的层级关系

```text
用户目标
  ↓
Orchestrator / LangGraph
  ↓
Capabilities
  ├─ ContextPlanningCapability
  ├─ ConversationUnderstandingCapability
  ├─ ReplyGenerationCapability
  ├─ ReplyReviewCapability
  └─ TaskLinkageCapability
  ↓
Tools / 平台动作
  ├─ wecom 打开未读
  ├─ wecom 抓消息
  ├─ task_lookup / task_create / task_update
  └─ send_reply
  ↓
真实世界副作用
```

这张图要表达的是：

- capability 负责业务判断
- runtime 负责组织流程
- tool 负责具体动作
- 真正的副作用必须被 runtime 托管

### 图 2：如果按 Hermes 风格理解，会是什么样

```text
用户目标
  ↓
Hermes Runtime / Planner
  ↓
Plan
  ├─ 找未读会话
  ├─ 抓消息
  ├─ 判断是否需要更多上下文
  ├─ 生成回复
  ├─ 审核回复
  ├─ 必要时创建/更新任务
  └─ 满足条件时发送
  ↓
Tools + 平台级 Skills
  ├─ wecom_capture_conversation
  ├─ wecom_send_reply
  ├─ task_lookup / task_create / task_update
  ├─ reply_review workflow
  └─ unread triage workflow
```

这张图要表达的是：

- Hermes 更像一个通用 runtime/harness
- 你的业务能力会被拆成 Hermes 可编排的 tools 和 workflows
- 整体流程控制更多交给 Hermes

### 图 3：当前项目与平台级 Skill 的关系

```text
当前项目
  ├─ agent_capabilities.py
  │   ├─ ContextPlanningCapability
  │   ├─ ReplyGenerationCapability
  │   ├─ ReplyReviewCapability
  │   └─ TaskLinkageCapability
  ├─ agent_tools.py
  └─ orchestrator.py

平台级 Skill（例如 Codex 风格）
  ├─ 某个 skill 目录
  │   ├─ SKILL.md
  │   ├─ scripts/
  │   ├─ references/
  │   └─ assets/（可选）
```

这张图要表达的是：

- 当前项目里的 `Capability` 是代码内业务分层
- 平台级 `Skill` 是一个可被通用 agent runtime 发现和复用的目录化包
- 两者都可以叫“能力”，但不是同一个层面的东西

### 图 4：当前项目一次 `run-once` 的时序图

```text
run-once
  ↓
Platform Runtime
  ├─ 打开未读列表
  ├─ 打开第一个未读会话
  └─ 切到目标会话
  ↓
Platform Adapter
  └─ 抓取当前会话消息快照
  ↓
事实层 / Store
  ├─ 识别本轮新增消息
  ├─ 过滤重复消息
  ├─ 更新未读记录
  └─ 读取会话游标
  ↓
ConversationContextService
  ├─ 组装基础上下文
  └─ 生成 base_context
  ↓
ContextPlanningCapability
  ├─ 判断基础上下文是否足够
  └─ 决定是否补查 tool
  ↓
Tools（按需）
  ├─ conversation_history_lookup
  ├─ conversation_summary_lookup
  ├─ task_lookup
  └─ unread_message_lookup
  ↓
ConversationContextService
  └─ 生成最终 context
  ↓
ConversationUnderstandingCapability
  └─ 生成 understanding result
  ↓
ReplyGenerationCapability
  └─ 基于 understanding result 生成 reply draft + task semantics
  ↓
ReplyReviewCapability
  ├─ approve
  ├─ revise
  └─ human_required / reject
  ↓
TaskLinkageCapability
  └─ 判断任务副作用是否允许执行
  ↓
Runtime / Orchestrator
  ├─ 执行 task_create / task_update
  ├─ 满足条件时发送消息
  ├─ 落库 AI 回复 / 草稿
  ├─ 更新 processed / cursor
  └─ 切回单聊
```

这张图要表达的是：

- `run-once` 已经不是“抓消息后直接调一次模型”
- 它现在包含平台交互、事实层、上下文组装、能力判断、工具补充、审核闭环、副作用执行
- 这正是一个真实 Agent 系统逐步长出来的过程

## 当前项目里，可以怎样理解 tool calling

当前可以把 tool calling 分成几个层次：

### 1. 预取型

- 系统先查完工具结果
- 模型只消费结果

这是最简单的一层。

### 2. 语义型执行

- 模型输出 `task_tool_call`
- Runtime 执行 `task_create / task_update`

这是当前已经真实在用的形式。

### 3. 半动态上下文补充

- 基础上下文先给 planner
- planner 判断需要哪些读取型 tool
- Runtime 执行 tool
- 再把结果给主 Agent

这是项目当前最新的阶段。

### 4. 完整多轮动态 tool calling

这一层意味着：

- 同一个 agent 在一次任务里可以连续多轮请求 tool
- tool 结果不断回灌
- 直到 agent 自己决定停止

项目目前还没完全走到这一步，但已经朝这个方向演进。

## 为什么这份项目经历适合 0 基础学习者

因为它让你看到一件非常重要的事：

AI Agent 不是某个神秘框架的名字，而是一种逐步长出来的系统能力。

你会亲眼看到：

- 为什么要有上下文
- 为什么要有状态
- 为什么要有审核
- 为什么要有工具
- 为什么要有内部能力分层
- 为什么要把平台能力和 Agent 能力分开

这种基于真实工程问题倒逼出来的学习方式，通常比直接看抽象概念更扎实。

## 后续每轮迭代建议如何记录

后续文档可以持续追加以下内容：

### 1. 本轮目标

例如：

- 降低 token 浪费
- 抽取 capability 结构
- 引入多轮 tool calling
- 增加长期主题记忆

### 2. 为什么要做

记录这轮迭代背后的工程问题，而不是只写“改了什么”。

### 3. 改动方案

记录：

- 新增了哪些服务
- 哪些职责被拆出来了
- 哪些旧逻辑被替代了

### 4. 学到的 Agent 概念

每次迭代都明确写出这轮对应的 Agent 学习点。

例如：

- 这轮学到的是“tool calling”
- 这轮学到的是“上下文治理”
- 这轮学到的是“capability 与 runtime 的区别”

### 5. 风险与未完成项

这一步很重要，因为真实 Agent 开发永远是渐进式演进。

## 当前建议的学习顺序

如果你要把这个项目当作自己的 Agent 学习主线，建议按这个顺序理解代码：

1. 先看平台层
- 明白系统如何接触真实世界

2. 再看事实层
- 明白消息、游标、未读、任务是怎么存和查的

3. 再看 `ConversationContext`
- 明白 Agent 真正吃进去的上下文是什么

4. 再看生成 + 审核闭环
- 明白 Agent 不是一次 prompt，而是一个状态流转过程

5. 再看 tool 和 task linkage
- 明白 Agent 怎么开始借助外部能力

6. 最后再看 capability / runtime 抽象
- 明白为什么要做更高层的结构化演进

## 当前阶段小结

截至目前，这个项目已经不再只是“企业微信自动回复脚本”。

它已经具备了一个可学习、可演进的本地 Agent 原型所需的大部分核心元素：

- 真实输入输出
- 会话事实层
- 上下文构建
- LLM 生成
- 审核闭环
- 工具语义
- 任务联动
- 半动态上下文补充

后续最值得继续学习和演进的方向是：

- 将隐式能力显式收敛成 capability
- 继续减少无效上下文注入
- 逐步演进到更标准的多轮 tool calling runtime

这份文档也应随之持续更新。

如果需要对“当前 capability/runtime 第一阶段”做阶段性复盘，可结合阅读：

- [milestone_capability_runtime_phase1.md](./milestone_capability_runtime_phase1.md)
