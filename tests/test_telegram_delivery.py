"""Regression coverage for report symbols rejected by Telegram's Markdown parser."""
import asyncio
from html import escape, unescape
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.platform.notifications.notifier import NotifierManager


@pytest.mark.parametrize("title", ["盘中报告 <A&B>", ""])
def test_telegram_escapes_report_text_without_markdown_parsing(monkeypatch, title):
    client = AsyncMock()
    client.post.return_value = MagicMock(json=lambda: {"ok": True})
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("src.platform.notifications.notifier.httpx.AsyncClient", lambda **kwargs: context)
    monkeypatch.setattr("src.platform.notifications.notifier.get_global_proxy", lambda: "")
    content = "historical_context [未闭合 *符号\n价格 < 10 & 风险 > 2"

    asyncio.run(NotifierManager()._send_telegram(
        {"bot_token": "test-token", "chat_id": "123"}, title, content))

    payload = client.post.call_args.kwargs["json"]
    assert payload["parse_mode"] == "HTML"
    expected = f"<b>{escape(title)}</b>\n\n{escape(content)}" if title else escape(content)
    assert payload["text"] == expected


def test_telegram_truncates_before_html_escaping_and_preserves_report_link(monkeypatch):
    client = AsyncMock()
    client.post.return_value = MagicMock(json=lambda: {"ok": True})
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("src.platform.notifications.notifier.httpx.AsyncClient", lambda **kwargs: context)
    monkeypatch.setattr("src.platform.notifications.notifier.get_global_proxy", lambda: "")
    link = "https://example.com/report?stock=600519&session=intraday"
    asyncio.run(NotifierManager()._send_telegram(
        {"bot_token": "test-token", "chat_id": "123"}, "盘中报告", "<&" * 3000 + "\n\n" + link))

    payload = client.post.call_args.kwargs["json"]
    assert payload["parse_mode"] == "HTML"
    assert payload["text"].startswith("<b>盘中报告</b>\n\n")
    body = payload["text"].removeprefix("<b>盘中报告</b>\n\n")
    plain = unescape(body)
    assert body == escape(plain)  # Every escaped entity remains intact.
    assert len("盘中报告\n\n" + plain) <= 3900
    assert "内容过长已截断" in plain and plain.endswith(link)


def test_telegram_always_uses_the_custom_sender(monkeypatch):
    """Telegram 一律走自定义发送：只有自己发请求才能读到迁移与错误码。"""
    from src.platform.notifications.notifier import build_apprise_url

    config = {"bot_token": "test-token", "chat_id": "-1006031292438"}
    # 没有代理时也不能退回 Apprise：Apprise 只会给出“发送失败”。
    assert build_apprise_url("telegram", config) is None

    notifier = NotifierManager()
    notifier.add_channel("telegram", config)
    assert notifier._custom_channels == [("telegram", config)]
    assert notifier._channel_count == 1


def test_telegram_retries_with_migrated_supergroup_chat_id(monkeypatch):
    """群组升级为超级群后，旧 chat_id 失效，应按 migrate_to_chat_id 重发一次。"""
    responses = [
        {
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: group chat was upgraded to a supergroup chat",
            "parameters": {"migrate_to_chat_id": -1006031292438},
        },
        {"ok": True, "result": {"message_id": 5}},
    ]
    client = AsyncMock()
    client.post.side_effect = [MagicMock(json=lambda: responses[0]), MagicMock(json=lambda: responses[1])]
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("src.platform.notifications.notifier.httpx.AsyncClient", lambda **kwargs: context)
    monkeypatch.setattr("src.platform.notifications.notifier.get_global_proxy", lambda: "")

    notifier = NotifierManager()
    asyncio.run(notifier._send_telegram(
        {"bot_token": "test-token", "chat_id": "-5092912875"}, "测试通知", "内容"))

    assert client.post.call_count == 2
    assert client.post.call_args_list[0].kwargs["json"]["chat_id"] == "-5092912875"
    assert client.post.call_args_list[1].kwargs["json"]["chat_id"] == "-1006031292438"
    assert notifier.telegram_migrations == {"-5092912875": "-1006031292438"}


def test_telegram_reports_the_new_chat_id_when_the_retry_also_fails(monkeypatch):
    """重发仍失败时，错误信息要带上新的 chat_id，便于直接修复配置。

    真实的第二次请求发往新的超级群，Telegram 不会再返回 migrate_to_chat_id，
    所以这条提示由首次触发重试的那一层补上。
    """
    responses = [
        {
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: group chat was upgraded to a supergroup chat",
            "parameters": {"migrate_to_chat_id": -1006031292438},
        },
        {
            "ok": False,
            "error_code": 403,
            "description": "Forbidden: bot was blocked by the user",
        },
    ]
    client = AsyncMock()
    client.post.side_effect = [MagicMock(json=lambda: responses[0]), MagicMock(json=lambda: responses[1])]
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("src.platform.notifications.notifier.httpx.AsyncClient", lambda **kwargs: context)
    monkeypatch.setattr("src.platform.notifications.notifier.get_global_proxy", lambda: "")

    notifier = NotifierManager()
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(notifier._send_telegram(
            {"bot_token": "test-token", "chat_id": "-5092912875"}, "测试通知", "内容"))

    message = str(excinfo.value)
    assert "Forbidden: bot was blocked by the user" in message
    assert "请把 chat_id 改为 -1006031292438" in message
    assert client.post.call_count == 2  # 只重试一次，不无限递归
