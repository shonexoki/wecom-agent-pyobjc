# 存储结构说明

本文档基于当前代码实现整理，覆盖以下内容：

- SQLite 表结构与字段含义
- 消息去重与未读识别逻辑
- `run-once` 主流程中的落库路径

当前数据库初始化逻辑位于：

- [task_store.py](/Users/xiaomeng/Downloads/prod_log/guonei/private_cloud/gc/wecom-agent-pyobjc/src/wecom_agent/task_store.py)

主流程编排位于：

- [orchestrator.py](/Users/xiaomeng/Downloads/prod_log/guonei/private_cloud/gc/wecom-agent-pyobjc/src/wecom_agent/orchestrator.py)

数据模型定义位于：

- [models.py](/Users/xiaomeng/Downloads/prod_log/guonei/private_cloud/gc/wecom-agent-pyobjc/src/wecom_agent/models.py)

## 总览

当前 SQLite 中已明确存在 4 张表：

- `tasks`
- `processed_messages`
- `conversation_cursors`
- `inbound_messages`

这 4 张表分工如下：

- `tasks`
  任务清单主表，存储人工需要跟进的事项。
- `processed_messages`
  消息处理幂等表，用于判定某条消息是否已经被处理过，避免重复回复或重复入库。
- `conversation_cursors`
  会话游标表，用于记录某个会话已经处理到哪一条消息，辅助识别“本轮新增消息”。
- `inbound_messages`
  入站消息事实表，用于保存本轮抓取到的新增对方消息，供人工回看、后续摘要、审计分析使用。

## 表结构

### `tasks`

用途：

- 存储任务清单中的任务项。
- 当前设计中，只有明确需要人工介入的内容才应进入该表。

字段：

- `id`
  自增主键。
- `title`
  任务标题。
- `requester`
  提出任务的人或会话来源。
- `priority`
  优先级，代码中对应 `Priority` 枚举：`P0` / `P1` / `P2` / `P3`。
- `status`
  任务状态，代码中对应 `TaskStatus` 枚举：`todo` / `doing` / `blocked` / `done`。
- `progress`
  任务进展说明。
- `due_at`
  截止时间，可为空。
- `blocking_reason`
  阻塞原因。
- `created_at`
  创建时间，默认 `current_timestamp`。
- `updated_at`
  更新时间，默认 `current_timestamp`，并通过触发器在更新时自动刷新。

补充：

- 存在触发器 `tasks_updated_at`，每次更新任务时自动刷新 `updated_at`。

### `processed_messages`

用途：

- 记录已经处理过的消息。
- 主要用于幂等控制，避免消息重复处理。

字段：

- `conversation_name`
  会话名称。
- `message_fingerprint`
  消息指纹。
- `message_text`
  消息文本快照。
- `created_at`
  记录创建时间。

主键：

- `(conversation_name, message_fingerprint)`

设计说明：

- 同一会话内，某个 `message_fingerprint` 只能落库一次。
- 当前表中既可能存单条入站消息的指纹，也可能存一次聚合处理文本的指纹。
- `message_text` 字段有兼容性补齐逻辑，旧库没有该字段时会通过 `alter table` 自动补齐。

### `conversation_cursors`

用途：

- 记录某个会话上一次处理到的“最后一条消息”的位置特征。
- 用于下一轮抓取时识别新增消息范围。

字段：

- `conversation_name`
  会话名称，主键。
- `last_message_fingerprint`
  上次处理到的最后一条消息的指纹。
- `last_message_sender`
  上次处理到的最后一条消息发送人。
- `last_message_timestamp_hint`
  上次处理到的最后一条消息时间提示。
- `last_message_text`
  上次处理到的最后一条消息文本。
- `updated_at`
  游标更新时间。

主键：

- `conversation_name`

设计说明：

- 每个会话只保留一个游标。
- 游标并不保存“所有历史”，只保存最近一次处理锚点。

### `inbound_messages`

用途：

- 保存抓取到的新增对方消息。
- 用于未读消息回看、后续人工处理、后续 LLM 摘要分析。

字段：

- `conversation_name`
  会话名称。
- `message_fingerprint`
  消息指纹。
- `sender`
  发送人。
- `timestamp_hint`
  消息时间提示。
- `message_text`
  消息文本内容。
- `captured_at`
  抓取入库时间。

主键：

- `(conversation_name, message_fingerprint)`

设计说明：

- 同一会话中，同一条消息只保留一份。
- 当前 `upsert` 策略会在冲突时更新 `sender`、`timestamp_hint`、`message_text`，但不刷新 `captured_at`。

## 数据模型映射

代码中的数据结构与表之间关系如下：

- `TaskRecord`
  对应 `tasks`
- `ConversationCursor`
  对应 `conversation_cursors`
- `InboundMessageRecord`
  对应 `inbound_messages`
- `ChatMessage`
  不是数据库表，表示一次抓取时识别出的单条聊天消息

其中 `ChatMessage` 字段包括：

- `sender`
- `text`
- `is_from_self`
- `timestamp_hint`

## 消息判重与未读识别逻辑

当前逻辑是“两层控制”：

- 会话级增量识别：依赖 `conversation_cursors`
- 消息级幂等控制：依赖 `processed_messages`

### 1. 候选入站消息筛选

从 `snapshot.messages` 中筛出：

- `is_from_self == False`
- `text.strip()` 非空

只有满足以上条件的消息才会被视为候选入站消息。

### 2. 读取历史锚点

系统会从存储中读取：

- 当前会话的 `conversation_cursor`
- 当前会话最近的 `processed_message_texts`
- 当前会话最近的 `processed_fingerprints`

这些数据共同用于判断本轮哪些消息是新增。

### 3. 优先按游标定位“最后已处理消息”

主流程会尝试定位当前会话中“最后一条已处理消息”在本轮抓取消息列表中的位置。

如果能定位到：

- 则该位置之前的消息都视为历史消息
- 该位置之后的消息视为新增消息

这一步可以最大限度减少重复处理。

### 4. 无法定位锚点时的兜底逻辑

如果当前会话没有可靠游标锚点，则走兜底识别。

从现有实现和设计约束看，兜底逻辑包括：

- 对首次出现的会话，不直接把全部历史消息都当成新增
- 会结合“最近时间窗口”策略，仅保留较新的消息作为初始新增候选

这样可以降低首次抓取时把大量历史聊天误当成新消息的风险。

### 5. `processed_messages` 的作用

`processed_messages` 主要解决两个问题：

- 同一条消息被反复抓取时，不要重复处理
- 同一轮消息组合在 LLM 决策阶段，不要反复触发

当前实现中它保存两类指纹：

- 单条消息指纹
- 聚合后的本轮消息文本指纹

因此它既是“消息幂等表”，也承担了一部分“处理批次幂等”的职责。

## `run-once` 的落库路径

`run-once` 主流程大致如下：

1. 点击“未读”
2. 打开未读列表第一条会话
3. 抓取当前会话消息
4. 识别本轮新增入站消息
5. 根据白名单分流
6. 必要时进入 LLM 生成与审核
7. 必要时发送回复
8. 更新去重状态和会话游标
9. 最后切回“单聊”

### 场景 A：当前会话没有新增消息

如果 `_new_inbound_messages(snapshot)` 返回空：

- 不写入 `inbound_messages`
- 不写入 `processed_messages`
- 不更新 `conversation_cursors`
- 直接返回 `skipped=True`

### 场景 B：命中新增消息，但未命中白名单

这是当前“只抓取，不自动回复”的路径。

落库动作：

1. 将每条新增消息写入 `inbound_messages`
2. 将每条新增消息写入 `processed_messages`
3. 使用最后一条新增消息更新 `conversation_cursors`

不会发生的动作：

- 不进入自动回复发送
- 不创建任务
- 不更新任务状态

这条路径的目标是：

- 保留新增未读消息事实
- 防止下一轮重复把这些消息当成新增
- 允许后续人工回看或做摘要分析

### 场景 C：命中新增消息，且命中白名单

这是当前主链路的完整处理路径。

落库动作顺序为：

1. 先将每条新增消息写入 `inbound_messages`
2. 调用 LLM 决策与审核链路
3. 如果命中白名单且 LLM 最终决策为 `AUTO_REPLY`，尝试发送自动回复
4. 将本轮聚合消息文本指纹写入 `processed_messages`
5. 将每条新增消息指纹分别写入 `processed_messages`
6. 使用最后一条新增消息更新 `conversation_cursors`
7. 如决策要求人工介入，才允许写入或更新 `tasks`

设计含义：

- `inbound_messages` 保留原始新增消息事实
- `processed_messages` 保证本轮和单条消息都不会重复处理
- `conversation_cursors` 保证后续轮询能从正确位置继续
- `tasks` 只承载真正需要人工处理的事项，不承载普通闲聊或普通咨询

## 当前设计上的几个关键点

### 1. 非白名单消息也会落库

这是当前设计的重要原则。

非白名单消息虽然不会自动回复，但仍然会：

- 抓取
- 识别新增
- 落库
- 推进游标

这样后续可以支持：

- 人工查看今日未读消息
- 对未自动回复消息做摘要
- 做审计与回放

### 2. 游标推进以“最后一条新增消息”为准

当前 `run-once` 在识别出 `new_messages` 后，会取最后一条消息来更新 `conversation_cursors`。

这意味着：

- 下一轮会以该消息作为已处理锚点
- 新增消息判断依赖“最后一条新增消息是否稳定可复现”

### 3. `processed_messages` 同时记录消息级与批次级指纹

这是当前实现中需要特别注意的一点。

好处：

- 简化去重控制

代价：

- 语义上不够纯粹
- 后续如果要做更细粒度审计，可能需要拆成“单条消息处理记录”和“批次处理记录”两层

## 当前表结构的边界与后续可扩展点

当前结构已经足以支撑：

- 抓取新增消息
- 消息去重
- 会话游标推进
- 白名单自动回复主链路
- 非白名单未读消息留存

但目前还没有专门的表来记录：

- 自动回复审计
- LLM 生成结果与审核结果明细
- 发送成功 / 失败历史
- 人工回看状态
- 未读消息是否已人工确认

因此后续如果要完善“审计”和“人工回看入口”，建议新增专门的事实表或审计表，而不是继续把所有语义都压在 `processed_messages` 上。

## 建议的阅读顺序

如需继续分析或扩展，建议按以下顺序阅读代码：

1. `TaskStore.init_db()`
2. `TaskStore.upsert_inbound_message()`
3. `TaskStore.mark_message_processed()`
4. `TaskStore.upsert_conversation_cursor()`
5. `Orchestrator.run_once()`
6. `Orchestrator._new_inbound_messages()`
