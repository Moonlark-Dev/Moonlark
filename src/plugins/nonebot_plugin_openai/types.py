from typing import Literal, Optional, Awaitable, Callable, Any
from typing_extensions import TypedDict
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolMessageParam, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from pydantic import BaseModel

Message = ChatCompletionMessageParam | ChatCompletionToolMessageParam | ChatCompletionMessage
Messages = list[Message]


class FunctionParameter(TypedDict):
    type: str
    description: str
    required: bool


class FunctionParameterWithEnum(FunctionParameter):
    enum: set


class AsyncFunction(TypedDict):
    func: Callable[..., Awaitable[Any]]
    description: str
    parameters: dict[str, FunctionParameter | FunctionParameterWithEnum]


class StopSessionStrategy(TypedDict):
    strategy: Literal["throw"]


class ReplaceResponseStrategy(TypedDict):
    strategy: Literal["replace"]
    choice: Choice


TimeoutStrategy = ReplaceResponseStrategy | StopSessionStrategy


class FunctionParameterDefinition(BaseModel):
    type: str
    description: str
    required: bool = True
    enum: Optional[list[str]] = None
    name: str


class MoonlarkFunctionDefinition(BaseModel):
    description: str
    parameters: list[FunctionParameterDefinition]
    # 为 True 时 description / 参数 description 用 Jinja2 模板渲染（需显式启用，默认
    # 仍走 str.format，避免为所有工具付出模板编译开销，也避免误伤含花括号的普通文案）
    use_jinja: bool = False
