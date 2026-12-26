"""QQ 官方适配器视频消息段解析测试

QQ 官方接口的视频附件会由适配器转换成 ``video`` 消息段，再由 Alconna 转换成
``Video`` 段。此前 Chat 插件没有处理 ``Video`` 段，会把它当作特殊消息输出成
``[特殊消息: {'type': 'video', 'url': ...}]``，模型只能看到一串临时下载链接。
这里验证它和 OneBot 的视频文件一样被下载、交给 AI 描述，并输出 ``[视频(...): ...]``。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

VIDEO_URL = "https://multimedia.nt.qq.com.cn/download?appid=1415&format=origin&orgfmt=t264"


async def _fake_lang_text(key: str, user_id: str, *args, **kwargs) -> str:
    """用 zh_hans 里的真实模板渲染，避免依赖数据库中的语言包"""
    templates = {
        "parser.video": "[视频({}): {}]",
        "parser.file": "[文件({}): {}]",
        "parser.other": "[特殊消息: {}]",
    }
    return templates[key].format(*args)


def _qq_video_message(url: str = VIDEO_URL):
    from nonebot.adapters.qq import Message as QQMessage
    from nonebot.adapters.qq import MessageSegment as QQMessageSegment
    from nonebot_plugin_alconna import UniMessage

    return UniMessage.of(QQMessage([QQMessageSegment.video(url)]), adapter="QQ")


def _make_parser(uni_message):
    from nonebot_plugin_chat.utils.message import MessageParser

    event = SimpleNamespace(get_user_id=lambda: "123456")
    return MessageParser(uni_message, event, None, {}, "mlsid::--lang=zh_hans")  # type: ignore[arg-type]


async def test_parse_qq_video_segment(monkeypatch, tmp_path) -> None:
    from nonebot_plugin_chat.utils import file as file_module
    from nonebot_plugin_chat.utils import message as msg_module

    uni_message = _qq_video_message()
    # 先确认走的是 Alconna 的 Video 段（而不是 Other 段）
    assert [type(segment).__name__ for segment in uni_message] == ["Video"]

    async def fake_download(url: str, path) -> None:
        assert url == VIDEO_URL
        path.write_bytes(b"video-bytes")

    async def fake_describe(path, file_name: str, user_id: str) -> str:
        assert path.read_bytes() == b"video-bytes"
        assert file_name == "video.mp4"
        return "一只猫在跳舞"

    monkeypatch.setattr(file_module, "FILE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(file_module, "_download_file", fake_download)
    monkeypatch.setattr(file_module, "describe_video", fake_describe)

    parser = _make_parser(uni_message)
    with patch.object(msg_module.lang, "text", _fake_lang_text):
        result = await parser.parse()

    assert result == "[视频(video.mp4): 一只猫在跳舞]"
    assert "特殊消息" not in result
    assert list(tmp_path.glob("temp_*")) == [], "解析完成后应清理下载的临时视频文件"


async def test_parse_qq_video_segment_download_failure(monkeypatch, tmp_path) -> None:
    from nonebot_plugin_chat.utils import file as file_module
    from nonebot_plugin_chat.utils import message as msg_module

    async def broken_download(url: str, path) -> None:
        raise RuntimeError("network down")

    monkeypatch.setattr(file_module, "FILE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(file_module, "_download_file", broken_download)

    parser = _make_parser(_qq_video_message())
    with patch.object(msg_module.lang, "text", _fake_lang_text):
        result = await parser.parse()

    assert result == "[视频(video.mp4): 无法获取视频文件]"
    assert list(tmp_path.glob("temp_*")) == []


async def test_video_segment_kept_as_video_with_non_video_name(monkeypatch, tmp_path) -> None:
    """Video 段本身就代表视频，文件名扩展名不匹配时也不能退化成普通文件"""
    from nonebot_plugin_alconna import UniMessage, Video
    from nonebot_plugin_chat.utils import file as file_module
    from nonebot_plugin_chat.utils import message as msg_module

    async def fake_download(url: str, path) -> None:
        path.write_bytes(b"video-bytes")

    async def fake_describe(path, file_name: str, user_id: str) -> str:
        return f"描述 {file_name}"

    monkeypatch.setattr(file_module, "FILE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(file_module, "_download_file", fake_download)
    monkeypatch.setattr(file_module, "describe_video", fake_describe)

    parser = _make_parser(UniMessage(Video(url=VIDEO_URL, name="attachment.bin")))
    with patch.object(msg_module.lang, "text", _fake_lang_text):
        result = await parser.parse()

    assert result == "[视频(attachment.bin): 描述 attachment.bin]"
