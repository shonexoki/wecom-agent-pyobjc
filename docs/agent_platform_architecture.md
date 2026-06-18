# Agent 与平台适配分层设计

## 目标

当前项目已经具备：

- 抓取当前会话消息
- 打开未读并逐轮处理
- 调用 LLM 生成回复
- 调用 LLM 审核回复
- 自动发送回复

下一阶段的重点不应继续放在“企业微信自动化细节”，而应调整为：

- 将抓取消息、发送消息、前台切换等能力下沉为平台适配层
- 将消息理解、上下文构建、回复生成、审核、任务联动提升为通用 Agent 层
- 后续只要替换“输入/发送适配器”，就可以接入新的社交软件

## 总体分层

建议将系统拆成四层。

### 1. 平台适配层

职责：

- 打开会话
- 发现未读
- 抓取当前会话消息
- 发送文本
- 提供平台级元信息

这一层只解决“怎么从某个平台收消息、怎么把消息发回去”。

这一层不负责：

- 意图理解
- 任务判断
- 回复文案逻辑
- 审核策略

当前对应代码：

- `src/wecom_agent/adapters/macos_wecom.py`
- `src/wecom_agent/activity_monitor.py`
- `src/wecom_agent/automation_guard.py`

后续建议抽象为统一接口，例如：

- `ConversationInputProvider`
- `ConversationOutputProvider`
- `UnreadConversationProvider`
- `ForegroundInteractionGuard`

如果某个平台同时具备输入与输出能力，可以由一个适配器同时实现多个接口。

### 2. 会话事实层

职责：

- 维护消息事实
- 维护会话游标
- 构造短期历史上下文
- 维护长期摘要
- 提供任务、未读、历史消息等可检索事实

这一层输出的是“结构化上下文”，而不是平台原始节点树。

当前对应代码：

- `src/wecom_agent/task_store.py`
- `src/wecom_agent/models.py`
- `src/wecom_agent/orchestrator.py` 中的增量消息识别逻辑

下一步建议新增：

- `src/wecom_agent/conversation_context_service.py`
- `src/wecom_agent/message_repository.py`

其中 `ConversationContextService` 负责把以下内容组装起来：

- 本轮新增消息
- 最近若干条历史消息
- 最近机器人/人工回复
- 会话长期摘要
- 相关任务
- 当前会话游标

### 3. 通用 Agent 层

职责：

- 理解消息语义
- 判断是否需要回复
- 生成回复
- 审核回复
- 根据审核结果进行重试
- 判断是否需要联动任务

这一层不关心消息来自企业微信还是别的平台。

这一层只消费统一的 `ConversationContext`，并产出统一的 `AgentDecision`。

当前对应代码：

- `src/wecom_agent/agent_service.py`
- `src/wecom_agent/reply_review_service.py`
- `src/wecom_agent/langgraph_agent.py`
- `src/wecom_agent/rule_engine.py`

其中：

- `langgraph_agent.py` 继续作为 Agent 闭环编排核心
- `agent_service.py` 应从“吃一段 message_text”升级为“吃结构化上下文”
- `reply_review_service.py` 保持为独立审核节点
- `agent_capabilities.py` 作为内部能力语义层，显式表达：
  - `ContextPlanningCapability`
  - `ReplyGenerationCapability`
  - `ReplyReviewCapability`
  - `TaskLinkageCapability`

这里刻意不用 `skill` 命名，是为了避免和 Codex/平台规范中的目录化 Skill 概念混淆。

当前 capability 层仍然是“薄封装”阶段，主要作用是先把能力边界讲清楚，而不是立刻重写全部 runtime。
其中 `TaskLinkageCapability` 已开始承担一层真正的任务联动判断职责：

- 是否允许执行任务副作用
- 当前应走 `task_tool_call` 还是兼容 `task_update`
- 将“任务语义判断”和“任务写库执行”分离

### 4. Agent 工具层

职责：

- 为 LLM 提供可调用的外部工具
- 将“任务查询、未读摘要、历史检索、知识查询”统一成工具能力

这一层是后续把系统真正做成 AI Agent 的关键。

建议后续逐步标准化成：

- `TaskQueryTool`
- `ConversationHistoryTool`
- `UnreadSummaryTool`
- `KnowledgeLookupTool`
- `ReplyPolicyTool`

当前已有的雏形：

- `src/wecom_agent/unread_summary_service.py`
- `src/wecom_agent/task_store.py` 中的查询能力

## 当前主要耦合问题

当前代码能跑通，但还存在几类耦合。

### 1. Orchestrator 同时负责平台交互和业务决策

当前 `src/wecom_agent/orchestrator.py` 同时承担：

- 打开未读
- 抓取消息
- 做增量判断
- 调 Agent
- 调发送
- 切换回单聊

这使得它更像“企微流程脚本”，而不是平台无关的运行编排器。

建议逐步拆成：

- `PlatformRunner`：负责平台交互流程
- `ConversationContextService`：负责事实构建
- `AgentRuntimeService`：负责 Agent 闭环

### 2. DeliveryService 仍直接绑定 adapter

当前 `src/wecom_agent/delivery_service.py` 直接持有 `adapter` 并调用 `send_reply()`。

建议改为依赖统一输出接口，例如：

- `MessageSender.send_text(conversation_name, text)`

这样换平台时，`DeliveryService` 不需要变化。

### 3. AgentService 当前输入过薄

当前 `src/wecom_agent/agent_service.py` 的输入主要是：

- `conversation_name`
- `message_text`
- `tasks`

这会导致 Agent 无法稳定理解“之前在聊什么”。

建议改为输入：

- `conversation_profile`
- `new_messages`
- `recent_history_messages`
- `recent_self_messages`
- `conversation_summary`
- `related_tasks`
- `policy`

### 4. 平台模型与通用模型尚未分离

当前 `ChatMessage`、`ConversationSnapshot` 既被平台抓取使用，也被上层决策直接使用。

后续建议区分两类模型：

- 平台采集模型
- Agent 上下文模型

例如：

- `PlatformConversationSnapshot`
- `ConversationContext`
- `AgentDecision`
- `DeliveryRequest`

这样可以避免平台层字段污染 Agent 语义。

## 建议的目标目录结构

建议后续逐步收敛到类似结构：

```txt
src/wecom_agent/
  platforms/
    base.py
    macos_wecom/
      input_provider.py
      output_provider.py
      unread_provider.py
      guard.py

  context/
    conversation_context_service.py
    message_repository.py
    summary_repository.py

  agent/
    runtime_service.py
    planning_service.py
    review_service.py
    graph.py
    prompts/

  tools/
    task_query.py
    unread_summary.py
    conversation_history.py
    knowledge_lookup.py

  runtime/
    run_once_service.py
    run_loop_service.py

  storage/
    task_store.py
    models.py
```

当前阶段不需要一次性重命名全部目录，但重构方向应按这个边界推进。

## run-once 的目标流程

重构后的 `run-once` 建议语义如下：

1. 平台层发现并打开首个未读会话
2. 平台层抓取当前会话快照
3. 会话事实层识别本轮新增消息
4. 会话事实层构造 `ConversationContext`
5. 通用 Agent 层执行：
   - 理解
   - 生成
   - 审核
   - 重试
6. 若允许发送，则调用平台输出能力发送
7. 更新消息记录、游标、摘要、任务联动结果
8. 平台层恢复默认列表状态

这里最关键的是：

- 平台层只负责“操作平台”
- Agent 层只负责“理解和决策”

## ConversationContext 建议结构

后续建议围绕一个统一对象来组织 Agent 输入：

```txt
ConversationContext
  conversation_name
  platform
  captured_at
  new_messages
  recent_history_messages
  recent_self_messages
  conversation_summary
  related_tasks
  latest_cursor
  policy
```

其中：

- `new_messages` 是本轮必须响应的增量消息
- `recent_history_messages` 用于理解上下文连续性
- `recent_self_messages` 用于避免重复回复和答非所问
- `conversation_summary` 用于压缩长期记忆
- `policy` 用于约束白名单、黑名单、人工优先等规则

## 平台接口建议

后续建议先抽象三类平台接口。

### MessageInputProvider

职责：

- 抓取当前会话快照
- 返回结构化消息列表

建议接口：

- `capture_current_conversation()`

### UnreadConversationProvider

职责：

- 发现未读
- 切到未读列表
- 打开首个未读会话
- 恢复默认列表

建议接口：

- `open_first_unread_conversation()`
- `restore_default_sidebar()`
- `probe_unread_available()`

### MessageSender

职责：

- 校验发送目标
- 填充文本
- 执行发送

建议接口：

- `send_text(conversation_name, text)`

## 后续重构顺序

为了保持稳定性，建议按以下顺序推进。

### 第一步：先补上下文层，不动平台能力

新增：

- `conversation_context_service.py`

目标：

- 不改变企微适配器行为
- 先把 Agent 输入从 `combined_text` 升级为结构化上下文

### 第二步：抽象发送接口

把 `DeliveryService` 从直接依赖 `macos_wecom`，改为依赖 `MessageSender`。

### 第三步：抽象未读处理接口

把 `run-once` 中“点击未读、打开首条、切回单聊”的逻辑收口到平台接口。

### 第四步：调整 AgentService 输入模型

把当前 `message_text` 输入替换为 `ConversationContext`。

### 第五步：把任务、未读摘要、历史检索标准化成工具

这是后续向真正 Agent 化演进的核心步骤。

## 当前阶段的原则

当前阶段要坚持两个原则。

### 1. 工具层与 Agent 层边界清晰

企业微信抓取与发送是工具，不是核心业务。

核心业务应逐步上移到：

- 上下文构建
- 语义理解
- 回复生成
- 回复审核
- 工具调用

### 2. 保持最小可用迁移路径

不建议现在一次性大改所有文件名和目录。

当前更适合：

- 先新增抽象
- 再逐步把旧逻辑迁过去
- 迁移完成后删除旧耦合代码

最终目标不是“把企微代码写得更复杂”，而是“让企微只是一个可替换的平台插件”。
