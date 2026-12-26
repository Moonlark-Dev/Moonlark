# QQ Group

`nonebot_plugin_qq_group` 维护 QQ 官方 Bot 的群聊信息与群成员列表缓存，供
`everyday_wife`、`chat`、`message_summary` 等插件引用。

QQ 开放平台的[获取群基本信息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_info.get.html)
接口只对白名单机器人开放，因此插件把群信息缓存在数据库中，收到 QQ 群消息时登记该群
并在后台同步一次，之后由周期任务按缓存有效期刷新。

群成员列表不再调用[获取群成员列表](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_members.get.html)
接口，而是直接按 `nonebot_plugin_last_seen` 的记录判定：**近 14 天在本群说过话的
群员视为本群群员**。插件周期性把该活跃成员列表写入缓存表：

- `last_seen` 按平台原生用户 ID 存储（QQ 官方群里就是 `member_openid`），同一个
  主账号可能同时有多个平台账号 / 历史上按主账号写入的旧记录，查询时通过
  `MainAccountMapping` 归到主账号汇总去重，每个主账号只产出一个 `member_openid`：
  优先取记录里的非纯数字平台 ID；只有旧的主账号记录时，回退近期群消息（`message_summary`
  的 `GroupMessage.platform_user_id`）或反查子账号（优先非纯数字的 openid 候选）；
- 昵称优先取主账号 / openid 在 Moonlark 中的昵称，缺失时回退到近期群消息的发送者
  昵称，再用 `fill_user_nicknames` 补全没有昵称的已注册用户 / 未注册游客（`GuestUser`）；
- `last_seen` 插件未加载或查询失败时成员列表为空，不影响群基本信息的使用。

相关配置见 `.env.template` 中的 `QQ_GROUP_*` 配置项。

## 引用方式

```python
from nonebot_plugin_qq_group import get_group_member_ids

members = await get_group_member_ids(bot, group_openid)
```

插件导出 `QQGroupInfo` / `QQGroupMemberInfo` 两个数据类型，以及下列函数：

```python
async def get_group_name(bot: QQBot, group_openid: str) -> Optional[str]:
```

获取群名称，缓存缺失或过期时调用接口刷新，接口不可用时返回 `None`。

```python
async def get_group_member(group_openid: str, member_openid: str) -> Optional[QQGroupMemberInfo]:
```

按成员 openid 读取缓存的群成员信息（昵称等，角色与入群时间在不再调用成员列表接口后
统一为默认值），未缓存时返回 `None`。

```python
async def get_cached_group_members(group_openid: str) -> list[QQGroupMemberInfo]:
```

读取缓存的群成员列表（不调用接口）。

```python
async def get_group_member_nickname_map(group_openid: str) -> dict[str, str]:
```

构造「昵称 -> 成员 openid」映射，昵称优先取 Moonlark 中的昵称，没有时回退到缓存里
的群昵称。Chat 会话解析 @ 时使用该映射。

```python
async def get_group_member_ids(bot: QQBot, group_openid: str) -> list[str]:
```

获取群成员 openid 列表，缓存尚未建立或为空时按 lastseen 刷新一次。
`everyday_wife` 插件用它抽取群成员。

```python
async def ensure_group_members(bot: QQBot, group_openid: str) -> list[QQGroupMemberInfo]:
```

确保群成员缓存可用，从未同步过或缓存为空时从 lastseen 刷新一次。

```python
async def refresh_group_members(bot: QQBot, group_openid: str) -> list[QQGroupMemberInfo]:
```

忽略缓存有效期，按 lastseen 中近 14 天的活跃记录重建群成员缓存并补全昵称。
`bot` 参数只为兼容现有调用方保留，本函数不再调用 QQ 接口。

```python
async def fetch_group_members_from_last_seen(group_openid: str) -> list[QQGroupMemberInfo]:
```

直接从 lastseen 记录查询近 14 天在本群发过言的成员（按主账号汇总、最近活跃时间
倒序，返回前会还原 `member_openid` 与昵称）；插件未加载、没有记录或查询失败时返回空列表。

```python
async def refresh_group_info(bot: QQBot, group_openid: str) -> Optional[QQGroupInfo]:
```

调用接口刷新群基本信息，失败时返回 `None` 并把错误记录到缓存表中。

```python
async def remember_group(group_openid: str, bot_id: str = "") -> None:
```

登记一个 QQ 群（不调用接口），已存在时只补全 `bot_id`。

```python
async def sync_all_groups() -> None:
```

周期任务调用的同步入口，按缓存有效期刷新所有已登记群的群信息与群成员缓存。

## 底层接口

`nonebot_plugin_qq_group.client` 直接按 QQ 开放平台文档实现了适配器未提供的群基本
信息接口，导出 `QQGroupAPIError` / `QQGroupPermissionError`（11253 无权限）/
`QQGroupRateLimitError`（HTTP 429）以及 `fetch_group_info`。群成员列表接口不再使用。

## 数据表

- `nonebot_plugin_qq_group_info`：群基本信息与同步状态；
- `nonebot_plugin_qq_group_member`：群成员列表缓存（由 lastseen 近 14 天活跃成员生成）。

> 这两张表原先由 `nonebot_plugin_larkuser` 维护（表名 `nonebot_plugin_larkuser_qq_group_*`），
> 插件拆分时通过迁移改名，数据保留。
