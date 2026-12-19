from nonebot_plugin_items.base.properties import get_properties
from nonebot_plugin_items.base.stack import ItemStack
from nonebot_plugin_items.registry.registry import ResourceLocation
from nonebot_plugin_items.registry import ITEMS
from nonebot_plugin_items.base.gift import GiftItem
from ....lang import lang


class CatCan(GiftItem):

    # 商店售价 900vi；1 展示值约合 100vi，故为 +9。
    fav_value: float = 0.009

    def setupLang(self) -> None:
        self.lang = lang

    async def getDefaultName(self, stack: ItemStack) -> str:
        return await self.getText("gifts.cat_can.name", stack.user_id)

    async def getDescription(self, stack: ItemStack) -> str:
        return await self.getText("gifts.cat_can.description", stack.user_id)

    async def on_gift_used(self, stack, **kwargs):
        pass


LOCATION = ResourceLocation("moonlark", "cat_can")


def get_location() -> ResourceLocation:
    return LOCATION


ITEMS.registry(LOCATION, CatCan(get_properties(star=3, max_stack=99)))
