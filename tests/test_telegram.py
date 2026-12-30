from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import parse_qs

import httpx
import pytest

from app.logging_utils import RedactingFilter, configure_logging
from app.rich_ui import Button, Screen
from app.telegram import TelegramClient, TelegramError


def test_rich_message_uses_json_and_fallback_keyboard() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("sendRichMessage"):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})

    async def run() -> None:
        client = TelegramClient("secret-token")
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        screen = Screen("<h2>Title</h2>", rows=[[Button("Home", callback_data="nav:home")]])
        await client.send_rich(1, screen)
        payload = json.loads(requests[0].content)
        assert payload["rich_message"]["html"].startswith("<h2>")
        assert "text" not in payload
        await client.close()
    asyncio.run(run())


def test_rich_method_missing_falls_back_with_inline_keyboard() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("sendRichMessage"):
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse rich message"})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})

    async def run() -> None:
        client = TelegramClient("secret-token")
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        screen = Screen("<h2>Title</h2>", rows=[[Button("Home", callback_data="nav:home")]])
        await client.send_rich(1, screen)
        assert len(requests) == 2
        form = parse_qs(requests[1].content.decode())
        assert "tg-button" not in form["text"][0]
        keyboard = json.loads(form["reply_markup"][0])
        assert "inline_keyboard" in keyboard
        assert keyboard["inline_keyboard"][0][0]["style"] == "primary"
        await client.close()
    asyncio.run(run())


def test_429_has_retry_after_and_is_not_blindly_retried() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, json={"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 7}})

    async def run() -> None:
        client = TelegramClient("secret-token")
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with pytest.raises(TelegramError) as error:
            await client.call("getMe")
        assert error.value.retry_after == 7
        assert len(calls) == 1
        await client.close()
    asyncio.run(run())


def test_file_id_is_sent_as_file_id_not_opened_as_path() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"video": {"file_id": "AgAC_test"}}})

    async def run() -> None:
        client = TelegramClient("secret-token")
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await client.send_video_file(1, "AgAC_test", file_id=True)
        form = parse_qs(requests[0].content.decode())
        assert form["video"] == ["AgAC_test"]
        assert requests[0].headers["content-type"].startswith("application/x-www-form-urlencoded")
        await client.close()
    asyncio.run(run())


def test_http_logs_redact_telegram_token(caplog) -> None:
    configure_logging(logging.INFO, secrets=("secret-token",))
    caplog.set_level(logging.INFO, logger="httpx")

    async def run() -> None:
        client = TelegramClient("secret-token")
        await client._client.aclose()
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"ok": True, "result": {}})
            )
        )
        await client.call("getMe")
        await client.close()

    asyncio.run(run())
    assert "secret-token" not in caplog.text
    assert "/bot[redacted]/getMe" in caplog.text


def test_log_filter_redacts_bearer_and_assignment_secrets() -> None:
    record = logging.LogRecord(
        "silentdl.test", logging.INFO, __file__, 1,
        "Authorization: Bearer shared-secret; token=another-secret", (), None,
    )
    RedactingFilter(("shared-secret", "another-secret")).filter(record)
    assert "shared-secret" not in record.getMessage()
    assert "another-secret" not in record.getMessage()
    assert "Bearer [redacted]" in record.getMessage()
