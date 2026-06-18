# WeCom Agent for macOS via pyobjc

本项目是一个仅服务当前使用人的本地企业微信 Agent。

它不依赖企业微信官方接口，而是基于 macOS `Accessibility API + pyobjc`，直接操作企业微信桌面端 UI，完成：

- 识别未读会话
- 打开会话并抓取消息
- 调用 LLM 判断意图、生成回复、审核回复
- 在白名单会话中自动发送回复
- 将未读消息和处理游标落库，支持后续回看与总结

## 当前状态

当前属于“可运行原型”阶段，主链路已经打通，但仍然依赖真实企业微信 UI 结构，版本升级或复杂消息类型变化后，可能需要继续校准。

适合当前用途：

- 单用户本机协同
- 后台分析 + 前台短时接管
- 白名单会话自动回复
- 未读消息落库与回看

不应视为当前已完全稳定的能力：

- 所有消息类型的完备解析
- 企业微信版本变动后的长期兼容
- 完全无人值守的长期稳定运行

## 核心能力

当前已经实现：

- 企业微信窗口定位与 UI 探测
- 左侧分组切换：`未读` / `单聊`
- 打开首个未读会话
- 右侧消息区结构化抽取
- 群聊发送人识别
- 图片占位 `【图片】`
- 本地 SQLite 落库：
  - 新增未读消息
  - 已处理消息
  - 会话游标
  - 任务清单
- 基于 LLM 的生成 + 审核 + 重试闭环
- 白名单自动发送
- 用户空闲门禁
- `run-once` 单轮处理
- `run-loop` 持久轮询
- 未读消息回看与 LLM 摘要
- 本地知识库检索

## 主流程

`run-once` 的主流程：

1. 等待用户空闲
2. 切到 `未读`
3. 打开首个未读会话
4. 抓取右侧消息
5. 筛选本轮新增消息
6. 调用 LLM 生成回复和任务判断
7. 调用 LLM 审核回复
8. 白名单命中且最终决策为 `AUTO_REPLY` 时发送
9. 切回 `单聊`
10. 落库消息、游标和处理结果

`run-loop` 的行为：

- 默认持久轮询
- 当未读为空时，不退出
- 使用基于斐波那契的退避等待继续轮询
- 一旦再次发现未读并处理，等待间隔重置为基础值
- `--max-rounds` 仅用于测试

## 消息抓取说明

当前打开未读会话后，会抓取右侧消息区中“当前可解析到的最近消息”，再结合本地游标、已处理消息指纹和最近我方消息锚点，筛出本轮真正新增的对方消息。

当前抓取策略说明：

- 抓取上限由 `WECOM_AGENT_MAX_MESSAGES` 控制，默认值为 `30`
- 实际保留的是“当前抓取结果中的最后 N 条消息”
- 如果会话刚打开时右侧消息区渲染不充分，系统会做一次轻量补采样，再取更完整的结果

当前基于真实联调观察到：

- 在当前企业微信版本和当前窗口布局下，单次稳定可解析到的有效消息数常见约为 `20` 条
- 这不是系统写死的固定上限，而是当前 UI 结构下的实际观测结果
- 现阶段先以这个观测结果作为可接受基线；如果后续实际使用中发现 `20` 条不足以覆盖最新未读消息，再继续增强滚动补抓策略

## 发送策略

当前发送控制已经收敛为：

- 命中黑名单：不发送
- 未命中白名单：不发送，但仍抓取并落库未读消息
- 命中白名单且 LLM 最终决策为 `AUTO_REPLY`：发送

所有自动回复统一追加后缀：

- `【该消息由ai助手生成】`

## 配置

推荐通过项目根目录 `.env` 管理配置。

可先复制模板：

```bash
cp .env.example .env
```

当前重点配置：

```env
WECOM_AGENT_LOG_LEVEL=INFO
WECOM_AGENT_LLM_CLIENT_MODE=langchain
WECOM_AGENT_KNOWLEDGE_DIR=./data/knowledge
WECOM_AGENT_KNOWLEDGE_ENABLED=true
WECOM_AGENT_AUTO_SEND_WHITELIST_FILE=./config/auto_send_whitelist.txt
WECOM_AGENT_AUTO_SEND_BLACKLIST_FILE=./config/auto_send_blacklist.txt
WECOM_AGENT_LLM_MODEL=gpt-4.1-mini
WECOM_AGENT_LLM_BASE_URL=
WECOM_AGENT_LLM_API_KEY=
WECOM_AGENT_AI_REPLY_SUFFIX=【该消息由ai助手生成】
WECOM_AGENT_IDLE_THRESHOLD_SECONDS=5
WECOM_AGENT_IDLE_WAIT_TIMEOUT_SECONDS=10
WECOM_AGENT_LOOP_IDLE_BASE_SECONDS=5
WECOM_AGENT_LOOP_IDLE_MAX_SECONDS=89
WECOM_AGENT_LOG_FILE=./tmp/logs/wecom_agent.log
```

说明：

- `WECOM_AGENT_LOG_LEVEL`
  控制日志级别，如 `DEBUG` / `INFO`
- `WECOM_AGENT_IDLE_THRESHOLD_SECONDS`
  用户空闲判定阈值，单位秒
- `WECOM_AGENT_IDLE_WAIT_TIMEOUT_SECONDS`
  等待用户进入空闲状态的超时时间，单位秒
- `WECOM_AGENT_LOOP_IDLE_BASE_SECONDS`
  `run-loop` 无未读时的基础轮询间隔，单位秒
- `WECOM_AGENT_LOOP_IDLE_MAX_SECONDS`
  `run-loop` 无未读时的最大轮询间隔，单位秒
- `WECOM_AGENT_LOG_FILE`
  日志文件路径；当前默认只写文件，不输出到控制台
- `WECOM_AGENT_AI_REPLY_SUFFIX`
  自动回复后缀，用于区分 AI 回复与人工回复
- `WECOM_AGENT_KNOWLEDGE_DIR`
  本地知识库目录，当前支持 `.md` / `.txt`
- `WECOM_AGENT_KNOWLEDGE_ENABLED`
  是否启用知识库检索
- `WECOM_AGENT_PII_REDACTION_ENABLED`
  是否在发往远端 LLM 前做结构化脱敏
- `WECOM_AGENT_PII_DICTIONARY_FILE`
  业务词典文件，用于补充客户名、项目名、设备名等词条

LLM 调用模式：

- `WECOM_AGENT_LLM_CLIENT_MODE=http`
  直接调用 OpenAI 兼容 HTTP 接口
- `WECOM_AGENT_LLM_CLIENT_MODE=langchain`
  通过 `langchain-openai` 调用，更贴近主流 Agent 开发方式
- `WECOM_AGENT_LLM_CLIENT_MODE=mock`
  不发真实请求，直接返回本地 mock 内容，适合测试 Agent 闭环

如果使用 mock，可额外配置：

```env
WECOM_AGENT_LLM_CLIENT_MODE=mock
WECOM_AGENT_LLM_MOCK_TEXT_RESPONSE=mock text response
WECOM_AGENT_LLM_MOCK_JSON_RESPONSE={"ok": true, "mode": "mock", "summary": "mock json response"}
```

如果使用第三方 OpenAI 兼容代理，通常只需要配置：

```env
WECOM_AGENT_LLM_BASE_URL=https://your-proxy.example.com/v1
WECOM_AGENT_LLM_API_KEY=sk-xxx
```

脱敏说明：

- 本地日志默认不脱敏，便于排查问题
- 仅在发往远端 LLM 前，对 `user_payload` 做结构化脱敏
- 当前内置规则覆盖：手机号、邮箱、IP、URL、路径、常见文件名、长 ID
- 业务敏感词可补充到 `config/redaction_dictionary.txt`

## 安装

```bash
cd wecom-agent-pyobjc
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e .
python -m wecom_agent.cli init-db
```

## 常用命令

### 基础调试

```bash
python -m wecom_agent.cli probe
python -m wecom_agent.cli dump-ui --max-depth 8
python -m wecom_agent.cli capture
python -m wecom_agent.cli run-once
python -m wecom_agent.cli run-loop
python -m wecom_agent.cli run-loop --max-rounds 5
tail -f tmp/logs/wecom_agent.log
```

### 分组与会话操作

```bash
python -m wecom_agent.cli click-filter --label 未读
python -m wecom_agent.cli click-filter --label 单聊
python -m wecom_agent.cli inspect-filter --label 未读
python -m wecom_agent.cli debug-filter --label 未读
python -m wecom_agent.cli open-conversation --name "某个会话"
```

### 任务与消息回看

```bash
python -m wecom_agent.cli add-task --title "示例任务" --requester "张三"
python -m wecom_agent.cli list-tasks
python -m wecom_agent.cli list-conversations
python -m wecom_agent.cli list-unread --only-unprocessed
python -m wecom_agent.cli list-unread --conversation "某个会话"
python -m wecom_agent.cli summarize-unread --only-unprocessed
python -m wecom_agent.cli summarize-unread --conversation "某个会话"
```

### 知识库调试

```bash
python -m wecom_agent.cli list-knowledge
python -m wecom_agent.cli debug-knowledge --query "总机 导航错乱 如何排查"
```

### 脱敏调试

```bash
python -m wecom_agent.cli debug-redaction --text "广东电信联系人张三电话 13800138000，服务器 10.1.2.2"
python -m wecom_agent.cli debug-redaction --payload-file ./tmp/redaction_payload.json
```

知识库当前是本地最小版：

- 从 `WECOM_AGENT_KNOWLEDGE_DIR` 扫描 `.md` / `.txt`
- 基于关键词命中做轻量检索
- 以 `knowledge_lookup` 读取型 tool 的形式接入 agent 上下文规划
- 当前先解决“能查到本地知识”，后续再升级为 embedding / rerank

### 发送链路最小化测试

```bash
python -m wecom_agent.cli send-hello-current
python -m wecom_agent.cli send-text --conversation "某个会话" --text "hello"
```

## 数据回看

当前支持三类回看入口：

- `list-conversations`
  查看已落库的会话清单
- `list-unread`
  查看已落库的未读消息记录
- `summarize-unread`
  对已落库未读消息调用 LLM 做摘要

适合的使用方式：

1. 先用 `list-conversations` 看有哪些会话
2. 再用 `list-unread --conversation ...` 看具体消息
3. 最后用 `summarize-unread --conversation ...` 看摘要

## 日志

默认日志级别建议：

- 日常运行：`INFO`
- 排障调试：`DEBUG`

例如：

```bash
WECOM_AGENT_LOG_LEVEL=DEBUG python -m wecom_agent.cli run-once
WECOM_AGENT_LOG_LEVEL=DEBUG python -m wecom_agent.cli run-loop --max-rounds 3
```

如果需要同时保存结构化输出和日志，建议分开 stdout / stderr：

```bash
WECOM_AGENT_LOG_LEVEL=DEBUG python -m wecom_agent.cli run-once > ../tmp/run-once.json 2> ../tmp/run-once.log
```

## 代码结构

```text
src/wecom_agent/
  cli.py
  config.py
  models.py
  task_store.py
  llm_client.py
  agent_service.py
  reply_review_service.py
  unread_summary_service.py
  rule_engine.py
  orchestrator.py
  activity_monitor.py
  automation_guard.py
  adapters/
    macos_wecom.py
prompts/
  agent_reply_system.txt
  reply_review_system.txt
  unread_summary_system.txt
```

## 补充文档

更详细的设计说明保留在独立文档中：

- [存储结构说明](docs/storage_schema.md)
- [交互流程与策略说明](docs/interaction_flow_and_policy.md)
- [任务联动设计](docs/task_linkage_design.md)
