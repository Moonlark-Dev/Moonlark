# nonebot_plugin_chat

基于 NoneBot2 的智能群聊插件，使机器人能够参与群聊并生成上下文感知的回复。

## 架构概览

```
┌─────────────────────────────────────────────────────┐
│                    Matcher (入口)                     │
│         接收消息/事件 → 分发到对应 Session             │
└──────────────────────┬──────────────────────────────┘
                       │
          ┌────────────┴────────────┐
          ▼                         ▼
   ┌─────────────┐          ┌──────────────┐
   │ GroupSession │          │PrivateSession│
   │   群聊会话    │          │   私聊会话    │
   └──────┬──────┘          └──────┬───────┘
          │                        │
          ▼                        ▼
   ┌──────────────────────────────────────┐
   │        MessageProcessor (核心)        │
   │  消息解析 → 上下文构建 → 回复生成      │
   └──────┬───────┬───────┬───────┬───────┘
          │       │       │       │
          ▼       ▼       ▼       ▼
     TokenBucket  ToolManager  AI Agent  StatusManager
      (流控)      (工具调用)   (自主推理)   (情绪状态)
```

## 核心组件

### MessageProcessor

消息处理核心，负责从消息队列中取出消息、解析、构建上下文并生成回复。

**关键职责：**
- 消息解析：`MessageParser` 处理 UniMessage，提取文本/图片/链接
- 上下文构建：`generate_additional_prompt` 注入用户画像、好感度、笔记、即时记忆、情绪状态
- 回复生成：调用 `MessageQueue.fetch_reply` 通过 OpenAI API 生成回复
- 工具调用：通过 `ToolManager` 管理可用工具（网页浏览、Wolfram Alpha、搜索引擎、B站解析、贴纸等）
- 即时记忆：每处理一定量消息后，调用 AI 从最近消息中提取即时记忆

### Chat Context（上下文管理）

会话上下文由 `core/context.py` 的 `ChatContext` 统一持有，`BaseSession` 与
`MessageQueue` 都不再自己保存消息。一个 `MessageQueue` 实例化一个 `ChatContext`。

- **存储**：`nonebot_plugin_chat_contextmessage`，`(session_id, context_index, index)`
  复合主键。`context_index` 只增不减，最大的就是最新会话；`index` 在同一
  `context_index` 内递增。`role` 为 system/user/assistant/tool，user 消息再按
  `sub_type` 分为 event/message/meta；`display_only` 标记只用于展示、不进入 LLM
  消息列表的消息（被拦截的用户消息、实际发送出去的回复）。
- **block**：事件总结的单位，默认 50 条消息一个 block（`block_id` 同时写进
  `SessionEvent`）。block 一旦提交给事件总结就立即冻结并启用新的 `block_id`，
  因此提前触发（例如第 30 条）得到的是独立 block。`block_id = 0` 是 system/meta
  前导消息，不参与事件总结与滑动窗口。
- **恢复与重置**：启动时恢复最大的 `context_index`；若最后一条消息早于当天 2:00
  则立即 reset。reset 会保存现有记录后换用新的 `context_index`，重新注入 system
  prompt 与会话元数据（meta）。内存中的消息每 5 分钟（以及每次定时任务）写回数据库。
- **锁定与 cursor**：`MessageQueue` 请求 LLM 时通过 `acquire_cursor()` 锁定 context
  并分配 `request_id`。`request_id` 只打在 message queue 推送上来的消息（LLM 输出与
  工具返回）上，请求结束由 cursor 汇报成功/失败，失败时只删除这些消息——user/system
  消息（含注入进请求的图片与提示）不会因为一次请求失败而丢失。锁定最长 10 分钟，
  缓冲队列出现 `trigger_type=all` 的消息时刷新限时，超时以失败解锁。cursor 失效后
  继续操作会抛 `MessageCursorClosed`。
- **双缓冲队列**：processor 推送的消息在锁定期间进入 processor 缓冲队列；一旦其中
  出现 `trigger_type=all` 的消息或事件，整队移交给 message queue 的缓冲队列，
  message queue 每轮请求先提交完整消息列表、再拉取该队列的增量消息（拉取即写入
  context）。请求结束后 processor 缓冲队列的剩余消息全部加入 context。
- **滑动窗口（仅 Gemini）**：Gemini 的前缀缓存约 5 分钟过期，距离上一次请求超过
  5 分钟时，从新到旧遍历 block，用 Decisions API 判断某个 block 的事件是否仍出现在最新
  block 的事件中，不再相关则删除该 block 及其之前的全部消息并更新 meta；最新 block
  永不删除。OpenAI 路径不再按空闲时长裁剪上下文，改为下面的缓存 heartbeat。
- **缓存 heartbeat（仅 OpenAI）**：按 AxonHub 实测的 OpenCode Go / DeepSeek V4.1 Flash
  预期 TTL 60 分钟，在距上次请求 20 分钟时发送一次心跳请求，复用当前上下文的完整
  前缀、工具定义和 `trace_id`（即网关的 `X-Opencode-Session`），只追加一条要求不回复的
  user 消息并限制输出 token，因此请求本身不会写回上下文。连续 3 次没有新消息的
  heartbeat 后停止；Moonlark 睡眠或上下文从未发出过请求时不发。累计 20 条真人消息、
  或每 3 次 heartbeat 时，记忆整理会合并进当次 heartbeat（不再额外单独发请求）。
  超过 60 分钟 TTL 后下一条消息到来时，先按旧策略滑动窗口再重置上下文（新
  `context_index`）；如果上次请求之后已有新消息/事件进入上下文则不会重置，避免丢消息。
- **归档**：每天 7:00 把最后一条消息超过三天的 context 从数据库搬到 LocalStore 的
  json（`core/context_archive.py`），并直接删除早于该截止时刻创建的 `SessionEvent`
  会话事件摘要。

### Token Bucket 流控

基于令牌桶算法控制回复频率，替代旧版的欲望（desire）机制。

```python
self.token_bucket = TokenBucket(10, -2)
```

- 每条消息按长度加权积累 token（短消息 0.8，长消息 1.0）
- 提及机器人额外加 1.0 token
- 回复时按字数消耗 token（每 18 字消耗 1 token）
- token 为负时禁止回复，定时恢复

### 消息截断检测

在非 @ 场景下，使用 AI 判断最近消息是否构成完整话题：

```python
is_truncated = await self.check_message_truncated()
```

如果 AI 返回 `true`，说明话题已自然结束，跳过回复，避免在话题切换后仍延续旧话题。

### 系统提示生成

每次生成回复前动态构建系统提示，注入以下上下文：

- 群聊名称和身份设定（`identity` prompt）
- 当前时间和情绪状态（`StatusManager`）
- 发送者信息：昵称、好感度、好感度等级、用户画像
- 关键词触发的笔记（`NoteManager`）
- 即时记忆（`InstantMemory`，带分类和过期等级）
- 最近活动记录（意识系统的行动历史）
- Token Bucket 余额

### 工具系统

通过 `ToolManager` 管理工具选择和调用：

| 工具 | 功能 |
|------|------|
| `browse_webpage` | 网页浏览 |
| `web_search` | 搜索引擎 |
| `request_wolfram_alpha` | 数学/科学计算 |
| `search_abbreviation` | 缩写查询 |
| `describe_bilibili_video` | B站视频解析（可选 `query` 参数用于查询视频中的具体内容） |
| `resolve_b23_url` | B站短链解析 |
| `vm_*` | 虚拟机操作（沙箱执行） |
| `StickerTools` | 表情包推荐和发送 |
| `query_memory` | 异步检索 note、会话 topic/事件、博客与聊天记录（`MemoryQueryAgent`） |

工具按场景选择：`group` 模式用于群聊回复，`agent` 模式用于 AI Agent 自主推理。

### AI Agent

`AskAISession` 封装了独立的 AI 推理会话，用于需要自主工具调用的复杂任务：

```python
ai_agent = AskAISession(lang_str, tool_manager)
receipt = await ai_agent.ask_ai(query)  # 立即返回受理提示，研究在后台进行
```

与普通回复不同，AI Agent 可以自主决定调用哪些工具并迭代推理。

`ask_ai` 是完全异步的工具：调用后立即返回一条「已转入后台」的受理提示，研究任务在后台继续执行；
处理完成后（失败时同样）通过触发类型为 `all` 的事件向会话汇报结果。
同一个 `query` 在完成前重复调用会复用已有任务，不会重复消耗 API。

`MemoryQueryAgent`（`utils/memory_query_agent.py`）是 `query_memory` 工具的后端，同样采用
异步受理 + 事件汇报。它会先收集当前时间、按查询召回的 note、query 命中关键词索引的 note、
各会话最近的 topic（带 `context_id` / `block_id`，并做相似话题去重）以及时间范围内（默认 5 天）
的博客标题，再按需调用 `search_notes_by_keyword`、`get_blog_by_id`、`get_block_messages`、
`search_web`（仅用于不理解的概念或新闻）和 `query_session_events` 补充信息，最终生成给 Moonlark
看的检索结论。`SessionEvent` 从本次改动起记录 `context_index`，以便精确定位 topic 所属的 block。

### 意识系统（Ego）

`MainSession` 作为机器人的"意识"，管理自主行为：

- **状态机**：`ACTIVE`（活跃）/ `SLEEPING`（睡眠）
- **无聊度检测**：遍历群聊，当多个群不活跃时触发自主行为
- **自主行动**：发私聊消息、写博客、休息等
- **睡眠控制**：每天 8:30 AI 决定当日睡眠时间，通过 `SleepController` 管理
- **定时思考**：每 5 分钟触发一次思考循环，决定是否采取行动

### 即时记忆

从最近消息中由 AI 提取的短期记忆，带分类和过期机制：

```python
await post_instant_memory(
    category="topic",
    content="用户在讨论 Python 异步编程",
    keywords=["Python", "异步"],
    expire_level=3,
)
```

- 按关键词匹配注入上下文
- 支持跨群关联
- 有过期等级控制生命周期

### 主动私聊

每小时遍历私聊会话（8:00-23:00），根据用户好感度和在线状态主动发起对话。

**继续聊**（`proactive_chat_continue_enabled`，默认开启）：如果某位好友最近一段时间（默认 3 小时）
和 Moonlark 聊过较多内容，即使该好友刚私聊过、处于用户静默期，也会用 Decisions API 判断刚才的话题
有没有继续聊下去的必要；判定通过后直接发起一次主动私聊。判定门槛与好感等级挂钩（好感越低越保守），
这类主动私聊同样占用该时段的主动私聊名额，并计入该用户的主动私聊冷却。

### 情绪系统

`StatusManager` 管理机器人的情绪状态，影响回复风格：

- 情绪状态（`MoodEnum`）影响系统提示中的语气描述
- 情绪保持度（`mood_retention`）控制情绪变化频率
- 情绪原因动态更新

## 回复决策流程

```
消息进入
  │
  ├─ 被 @ → 直接触发回复
  │
  ├─ 普通消息 → Token Bucket 检查
  │     │
  │     ├─ token ≤ 0 → 跳过
  │     │
  │     ├─ 冷却期内 → 跳过
  │     │
  │     ├─ 消息截断检测 → 话题已结束 → 跳过
  │     │
  │     └─ 概率采样 → 触发回复
  │
  └─ 事件（戳一戳/表情回应/撤回等）→ 概率触发
        └─ 戳一戳冷却：同一会话窗口内多次被戳时，触发概率按次数递减；
           不触发响应的事件以 trigger_type=none 进入上下文
```

## 用户行为评判

机器人可以对用户行为进行评分（-2 到 +2），影响好感度：

```python
await judge_user_behavior(nickname, score=1, reason="有趣的发言")
```

- 正分增加好感度，负分降低：每档 ±0.1 点展示值（+2 档 ±0.2 点），每日净变动最多 ±1.0 点
- 有冷却时间（正分 1 小时，负分 0.5 小时）和每日上限；数值平衡见 `docs/favorability.md`
- 评分后通过 reaction 反馈到具体消息

## 模型 Provider

Chat 的主模型可以在两套 SDK 之间切换，Provider 分两层（仅超级用户可修改）：

- **全局默认**：`/chat model <openai|gemini>`，保存在 `ChatGlobalSetting` 的
  `model_provider` 键中，所有没有单独设置的会话共用；`/chat model default` 恢复成
  `openai`；
- **分会话设置**：`/chat model <openai|gemini> <会话ID>`，保存在 `ChatSessionSetting`
  的 `(session_id, model_provider)` 中，只影响该会话（群聊与私聊都算会话，会话 ID 与
  Chat Context / 消息队列使用的是同一个键）；`/chat model default <会话ID>` 清除设置、
  重新跟随全局默认。

不带参数时显示命令规则与当前设置：全局默认、当前会话实际使用的 Provider，以及所有
单独设置的会话。会话名称只在现有缓存数据能支持时显示——活跃会话（仍在内存 `groups`
里）直接复用会话对象上的数据（私聊昵称、群聊经 `get_session_name()`，QQ 官方群优先命中
群信息缓存）；非活跃会话没有缓存可用，只显示会话 ID。

- `openai`（默认）：Chat 主模型走 `nonebot_plugin_openai`，模型用 `/model` 管理；
- `gemini`：Chat 主模型走 `nonebot_plugin_gemini`，模型用 `/gem-model` 管理。

切换只影响新建的请求：上下文里的消息始终是 OpenAI 风格的结构，两边可以原样互读，
不需要重置会话。除 Chat 主模型以外的调用都不随这里切换，仍使用各自插件配置的模型：
Ask AI 固定使用 `nonebot_plugin_openai`，Decision 判定、滑动窗口相关性判断、笔记整理、
Image Describe 等辅助调用同样如此。

Gemini 模式下还有两处差异（分会话设置同理）：

- **block 选择的等待时间缩短到 5 分钟**：Gemini 仍按 `ChatContext.run_sliding_window`
  在 5 分钟空闲后清理不再相关的历史 block；OpenAI 路径不做滑动窗口，而是在 20 分钟
  空闲时发送 cache heartbeat（预期 TTL 60 分钟，Gemini 不发送 heartbeat）；
- **图片被拦截后自动替换重试**：Gemini 返回 `IMAGE_SAFETY` / `SAFETY` /
  `PROHIBITED_CONTENT` 等拦截结果时，`MessageQueue.handle_blocked_images` 会把这些图片
  交给 OpenAI 插件的 Image Describe 模型总结成文字，替换掉请求里的图片与本地的上下文
  后重试（因此 System Prompt 会同时声明内嵌图片与「`[图片(图片ID): 图片描述]`」两种
  图片格式）。

## 文件结构

```
nonebot_plugin_chat/
├── core/
│   ├── processor.py      # MessageProcessor 核心处理
│   ├── context.py        # ChatContext 上下文管理（消息表 / block / 锁 / 滑动窗口）
│   ├── context_archive.py # 过期 context 的每日归档
│   ├── message.py        # MessageQueue 消息队列管理
│   ├── matchers.py       # 消息匹配器
│   ├── proactive_chat.py # 主动私聊
│   ├── ego/              # 意识系统
│   │   ├── main_session.py   # MainSession 主会话
│   │   └── sleep_controller.py # 睡眠控制
│   └── session/          # 会话管理
│       ├── base.py       # BaseSession 基类
│       ├── group.py      # GroupSession 群聊
│       └── private.py    # PrivateSession 私聊
├── utils/
│   ├── ai_agent.py       # AI Agent 推理会话
│   ├── tool_manager.py   # 工具管理
│   ├── tools/            # 工具实现
│   ├── note_manager.py   # 笔记系统
│   ├── instant_mem.py    # 即时记忆
│   ├── status_manager.py # 情绪状态管理
│   ├── sticker_manager.py # 贴纸管理
│   ├── token_bucket.py   # Token Bucket 流控
│   ├── prompt.py         # Prompt 模板管理
│   ├── message.py        # 消息解析工具
│   └── trigger.py        # 触发器
├── models.py             # 数据模型
├── enums.py              # 枚举定义
└── types.py              # 类型定义
```
