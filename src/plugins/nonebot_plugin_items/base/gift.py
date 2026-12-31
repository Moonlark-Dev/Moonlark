from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from .item import Item
from .properties import ItemProperties, get_properties

if TYPE_CHECKING:
    from .stack import ItemStack


class GiftItem(Item, ABC):
    """
    礼物物品基类

    继承此类的物品可以作为礼物赠送给机器人，会触发好感度增加和 AI 回复。
    """

    # 默认一份礼物 +1 展示值（内部值 0.001）。具体礼物按售价以「1 展示值 ≈ 100vi」
    # 覆盖；不要留空成 0.005（+5 展示值），那会让一份默认礼物等价于 5 次日常互动。
    fav_value: float = 0.001

    # 每个自然日最多可以赠送几个；0 表示不限制
    daily_gift_limit: int = 0

    # 每日上限的分组键：留空时按物品 ID 分别计数；多种礼物要共享同一个每日上限时填相同的值。
    # 计数键最终为 daily_gift_<分组键或物品 ID>，同一分组内当天送过任意一种都算已占用。
    daily_gift_group: str = ""

    def get_daily_gift_key(self) -> str:
        """每日赠送上限的计数键：填了分组键用分组键，否则按物品 ID 单独计数"""
        return f"daily_gift_{self.daily_gift_group or self.getLocation().getItemID()}"

    def __init__(self, properties: ItemProperties = get_properties()):
        super().__init__(properties)

    @abstractmethod
    async def on_gift_used(self, stack: "ItemStack", **kwargs: Any) -> Any: ...

    async def getGiftPrompt(self, stack: "ItemStack", user_nickname: str) -> str:
        item_name = await self.getName(stack)
        description = await self.getDescription(stack)

        if description:
            return await self.lang.text(
                "gift.prompt_with_description",
                stack.user_id,
                user_nickname,
                item_name,
                description,
            )
        return await self.lang.text("gift.prompt", stack.user_id, user_nickname, item_name)
