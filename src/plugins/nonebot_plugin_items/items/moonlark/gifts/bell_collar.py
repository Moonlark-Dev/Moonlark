from nonebot_plugin_items.base.properties import get_properties
from nonebot_plugin_items.base.stack import ItemStack
from nonebot_plugin_items.registry.registry import ResourceLocation
from nonebot_plugin_items.registry import ITEMS
from nonebot_plugin_items.base.gift import GiftItem
from ....lang import lang


class BellCollar(GiftItem):

    # 商店售价 450vi；1 展示值约合 100vi，故为 +4.5。
    fav_value: float = 0.0045

    def setupLang(self) -> None:
        self.lang = lang

    async def getDefaultName(self, stack: ItemStack) -> str:
        return await self.getText("gifts.bell_collar.name", stack.user_id)

    async def getDescription(self, stack: ItemStack) -> str:
        return await self.getText("gifts.bell_collar.description", stack.user_id)

    async def on_gift_used(self, stack, **kwargs):
        pass


LOCATION = ResourceLocation("moonlark", "bell_collar")


def get_location() -> ResourceLocation:
    return LOCATION


ITEMS.registry(LOCATION, BellCollar(get_properties(star=3, max_stack=99)))
