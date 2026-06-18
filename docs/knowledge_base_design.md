# 知识库设计

## 当前目标

这一阶段先做本地知识库最小实现，目标只有两点：

1. 让当前 agent 能按需查询本地知识
2. 保持现有 `capability + runtime + tool` 结构不被打乱

当前不引入向量库、不引入额外服务、不改动主业务决策链路。

## 当前方案

知识库以一个新的读取型 tool 接入：

- tool 名称：`knowledge_lookup`
- 数据源：`WECOM_AGENT_KNOWLEDGE_DIR`
- 当前支持文件：`.md` / `.txt`
- 检索方式：轻量关键词匹配

运行链路：

1. `ContextPlannerService` 先基于基础上下文判断是否需要知识库
2. 如果需要，请求 `knowledge_lookup`
3. `ConversationContextService` 通过 `AgentToolRegistry.collect_selected()` 拉取知识结果
4. 知识检索结果进入 `ConversationContext.tool_results`
5. 后续理解、生成、审核可统一读取这份结果

## 为什么先这样做

这样做的价值是：

- 结构稳定
- 易调试
- 易解释
- 后续易替换

也就是说，当前先把“知识增强入口”接稳，再决定是否升级到底层检索能力。

## 检索实现

`KnowledgeBaseService` 当前职责：

- 扫描本地知识目录
- 提取查询词
- 逐文件做命中统计
- 返回得分最高的若干条文档片段

当前返回结果包含：

- `path`
- `title`
- `score`
- `snippet`
- `matched_terms`

这类结果的好处是很适合联调：

- 人能直接看懂为什么命中
- 日志容易定位
- LLM 拿到后也容易引用

## 当前配置

`.env` 新增：

```env
WECOM_AGENT_KNOWLEDGE_DIR=./data/knowledge
WECOM_AGENT_KNOWLEDGE_ENABLED=true
WECOM_AGENT_KNOWLEDGE_MAX_HITS=5
WECOM_AGENT_KNOWLEDGE_SNIPPET_MAX_CHARS=280
```

## 当前命令

```bash
python -m wecom_agent.cli list-knowledge
python -m wecom_agent.cli debug-knowledge --query "总机 导航错乱 如何排查"
```

## 后续演进方向

后续可以按这个顺序增强：

1. 增加知识文档元数据
2. 增加更稳的切词与排序
3. 升级为 embedding 检索
4. 增加 rerank
5. 抽象为独立 knowledge capability 或平台级 skill 资源

当前先不推进这些，先以“本地可用、结构清晰”为主。
