"""Async Telegram Bot API client with native Rich Messages support.

The client intentionally uses HTTPX directly: aiogram versions commonly used
with UpPCoder do not expose the newer Rich Message methods consistently.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, BinaryIO

import httpx

from .rich_ui import RenderedMessage, RichMessageRenderer, Screen, rich_to_classic

log = logging.getLogger("silentdl.telegram")


class TelegramError(RuntimeError):
    def __init__(
        self,
        description: str,
        method: str,
        status_code: int = 0,
        *,
        unknown_outcome: bool = False,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"{method}: {description}")
        self.description = description
        self.method = method
        self.status_code = status_code
        self.unknown_outcome = unknown_outcome
        self.retry_after = retry_after


class TelegramClient:
    def __init__(
        self,
        token: str,
        *,
        api_base: str = "https://api.telegram.org",
        enable_rich: bool = True,
        connect_timeout: float = 20,
        read_timeout: float = 300,
    ) -> None:
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.enable_rich = enable_rich
        self._rich_supported: bool | None = None if enable_rich else False
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect_timeout, read=read_timeout, write=read_timeout, pool=20),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _form_value(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list, tuple)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    async def call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        json_payload: dict[str, Any] | None = None,
        files: dict[str, tuple[str, BinaryIO, str]] | None = None,
    ) -> Any:
        if payload is not None and json_payload is not None:
            raise ValueError("Use either form payload or JSON payload, not both")
        url = f"{self.api_base}/bot{self.token}/{method}"
        try:
            if files is not None:
                data = {k: self._form_value(v) for k, v in (payload or {}).items() if v is not None}
                response = await self._client.post(url, data=data, files=files)
            elif json_payload is not None:
                response = await self._client.post(url, json=json_payload)
            else:
                data = {k: self._form_value(v) for k, v in (payload or {}).items() if v is not None}
                response = await self._client.post(url, data=data)
        except httpx.TimeoutException as exc:
            # A timeout does not prove that Telegram did not apply the method.
            raise TelegramError("timeout; delivery outcome unknown", method, unknown_outcome=True) from exc
        except httpx.HTTPError as exc:
            raise TelegramError(f"network error: {type(exc).__name__}", method, unknown_outcome=True) from exc

        if response.status_code == 429:
            try:
                body = response.json()
                retry_after = int((body.get("parameters") or {}).get("retry_after", 1))
            except (ValueError, TypeError):
                retry_after = 1
            raise TelegramError("Too Many Requests", method, 429, retry_after=retry_after)
        if response.status_code >= 500:
            raise TelegramError(f"HTTP {response.status_code}; delivery outcome unknown", method, response.status_code, unknown_outcome=True)
        try:
            body = response.json()
        except ValueError as exc:
            raise TelegramError(
                f"non-JSON response (HTTP {response.status_code})",
                method,
                response.status_code,
                unknown_outcome=response.status_code >= 500,
            ) from exc
        if not isinstance(body, dict) or not body.get("ok"):
            description = body.get("description", "unknown Telegram error") if isinstance(body, dict) else "invalid response"
            raise TelegramError(str(description), method, response.status_code)
        return body.get("result")

    @staticmethod
    def _render(screen: Screen | RenderedMessage) -> RenderedMessage:
        return screen if isinstance(screen, RenderedMessage) else RichMessageRenderer.render(screen)

    @staticmethod
    def _rich_unavailable(exc: TelegramError) -> bool:
        text = exc.description.lower()
        return any(x in text for x in ("method not found", "can't parse", "cannot parse", "unsupported", "bad request"))

    async def send_rich(self, chat_id: int, screen: Screen | RenderedMessage, *, disable_notification: bool = False) -> dict[str, Any]:
        rendered = self._render(screen)
        if self._rich_supported is not False:
            try:
                result = await self.call(
                    "sendRichMessage",
                    json_payload={
                        "chat_id": chat_id,
                        "rich_message": rendered.rich_message,
                        "disable_notification": disable_notification,
                    },
                )
                self._rich_supported = True
                return result
            except TelegramError as exc:
                if exc.unknown_outcome or exc.status_code == 429:
                    raise
                if not self._rich_unavailable(exc):
                    raise
                log.warning("Rich messages unavailable for this bot/server; using classic fallback")
                self._rich_supported = False
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": rendered.classic_text,
            "parse_mode": "HTML",
            "disable_notification": disable_notification,
        }
        if rendered.reply_markup:
            payload["reply_markup"] = rendered.reply_markup
        return await self.call("sendMessage", payload)

    async def edit_rich(self, chat_id: int, message_id: int, screen: Screen | RenderedMessage) -> dict[str, Any]:
        rendered = self._render(screen)
        if self._rich_supported is not False:
            try:
                result = await self.call(
                    "editMessageText",
                    json_payload={
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "rich_message": rendered.rich_message,
                    },
                )
                self._rich_supported = True
                return result
            except TelegramError as exc:
                if exc.unknown_outcome or exc.status_code == 429 or "not modified" in exc.description.lower():
                    raise
                if not self._rich_unavailable(exc):
                    raise
                self._rich_supported = False
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": rendered.classic_text,
            "parse_mode": "HTML",
        }
        if rendered.reply_markup:
            payload["reply_markup"] = rendered.reply_markup
        return await self.call("editMessageText", payload)

    async def send_text(self, chat_id: int, text: str, *, reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("sendMessage", payload)

    async def answer_callback(self, callback_id: str, text: str = "", *, show_alert: bool = False) -> None:
        await self.call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text[:200], "show_alert": show_alert},
        )

    async def send_chat_action(self, chat_id: int, action: str = "upload_video") -> None:
        await self.call("sendChatAction", {"chat_id": chat_id, "action": action})

    async def _send_file(
        self,
        method: str,
        chat_id: int,
        source: str | Path,
        *,
        field: str,
        filename: str = "file",
        mime: str = "application/octet-stream",
        caption: str = "",
        extra: dict[str, Any] | None = None,
        file_id: bool = False,
        thumbnail: str | Path | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"chat_id": chat_id, **(extra or {})}
        if caption:
            data["caption"] = caption[:1024]
        is_path = isinstance(source, Path)
        if isinstance(source, str) and not file_id:
            try:
                is_path = Path(source).is_file()
            except (OSError, ValueError):
                is_path = False
        thumbnail_path: Path | None = None
        if thumbnail and not isinstance(thumbnail, str):
            thumbnail_path = Path(thumbnail)
        elif thumbnail and isinstance(thumbnail, str):
            try:
                candidate = Path(thumbnail)
                thumbnail_path = candidate if candidate.is_file() else None
            except (OSError, ValueError):
                thumbnail_path = None
            if thumbnail_path is None:
                data["thumbnail"] = thumbnail
        if (is_path and not file_id) or thumbnail_path is not None:
            source_handle = None
            thumbnail_handle = None
            try:
                files: dict[str, tuple[str, BinaryIO, str]] = {}
                if is_path and not file_id:
                    source_handle = Path(source).open("rb")
                    files[field] = (filename, source_handle, mime)
                else:
                    data[field] = str(source)
                if thumbnail_path is not None:
                    thumbnail_handle = thumbnail_path.open("rb")
                    files["thumbnail"] = ("cover.jpg", thumbnail_handle, "image/jpeg")
                return await self.call(method, data, files=files or None)
            finally:
                if source_handle:
                    source_handle.close()
                if thumbnail_handle:
                    thumbnail_handle.close()
        # A Telegram file_id is already an uploaded file and must not be opened
        # as a local path.
        data[field] = str(source)
        return await self.call(method, data)

    async def send_video_file(
        self,
        chat_id: int,
        source: str | Path,
        filename: str = "video.mp4",
        *,
        caption: str = "",
        duration: int | None = None,
        width: int | None = None,
        height: int | None = None,
        reply_to_message_id: int | None = None,
        thumbnail: str | Path | None = None,
        file_id: bool = False,
    ) -> dict[str, Any]:
        extra: dict[str, Any] = {"supports_streaming": True}
        if duration:
            extra["duration"] = duration
        if width:
            extra["width"] = width
        if height:
            extra["height"] = height
        if reply_to_message_id:
            extra["reply_to_message_id"] = reply_to_message_id
        try:
            return await self._send_file(
                "sendVideo", chat_id, source, field="video", filename=filename,
                mime="video/mp4", caption=caption, extra=extra, file_id=file_id, thumbnail=thumbnail,
            )
        except TelegramError as exc:
            if exc.unknown_outcome or exc.status_code == 429:
                raise
            # Codec/container rejection is a definite failure; a document is a
            # real fallback, not a fake success. Never retry unknown outcomes.
            log.warning("sendVideo rejected (%s); trying sendDocument", exc.description)
            doc_extra = {k: v for k, v in extra.items() if k not in {"supports_streaming", "duration", "width", "height", "thumbnail"}}
            return await self._send_file(
                "sendDocument", chat_id, source, field="document", filename=filename,
                mime="application/octet-stream", caption=caption, extra=doc_extra, file_id=file_id,
            )

    async def send_document(
        self, chat_id: int, source: str | Path, filename: str, *, caption: str = "", reply_to_message_id: int | None = None,
        file_id: bool = False,
    ) -> dict[str, Any]:
        extra = {"reply_to_message_id": reply_to_message_id} if reply_to_message_id else {}
        return await self._send_file("sendDocument", chat_id, source, field="document", filename=filename, caption=caption, extra=extra, file_id=file_id)

    async def send_audio(
        self, chat_id: int, source: str | Path, filename: str, *, caption: str = "", duration: int | None = None,
        title: str = "", performer: str = "", reply_to_message_id: int | None = None,
        file_id: bool = False,
    ) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if duration:
            extra["duration"] = duration
        if title:
            extra["title"] = title
        if performer:
            extra["performer"] = performer
        if reply_to_message_id:
            extra["reply_to_message_id"] = reply_to_message_id
        mime_by_ext = {
            ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
            ".opus": "audio/ogg", ".ogg": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac",
        }
        mime = mime_by_ext.get(Path(filename).suffix.lower(), "application/octet-stream")
        try:
            return await self._send_file("sendAudio", chat_id, source, field="audio", filename=filename, mime=mime, caption=caption, extra=extra, file_id=file_id)
        except TelegramError as exc:
            if exc.unknown_outcome or exc.status_code == 429:
                raise
            log.warning("sendAudio rejected (%s); trying sendDocument", exc.description)
            doc_extra = {"reply_to_message_id": reply_to_message_id} if reply_to_message_id else {}
            return await self._send_file(
                "sendDocument", chat_id, source, field="document", filename=filename,
                mime="application/octet-stream", caption=caption, extra=doc_extra, file_id=file_id,
            )

    async def send_photo(
        self, chat_id: int, source: str | Path, *, caption: str = "", reply_to_message_id: int | None = None,
        file_id: bool = False,
    ) -> dict[str, Any]:
        extra = {"reply_to_message_id": reply_to_message_id} if reply_to_message_id else {}
        return await self._send_file("sendPhoto", chat_id, source, field="photo", filename="cover.jpg", mime="image/jpeg", caption=caption, extra=extra, file_id=file_id)

    async def get_me(self) -> dict[str, Any]:
        return await self.call("getMe")

    async def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": json.dumps(["message", "callback_query", "pre_checkout_query"]),
        }
        if offset is not None:
            payload["offset"] = offset
        return await self.call("getUpdates", payload) or []

    async def delete_webhook(self) -> Any:
        return await self.call("deleteWebhook", {"drop_pending_updates": False})

    async def set_my_commands(self, commands: list[dict[str, str]]) -> Any:
        return await self.call("setMyCommands", {"commands": commands})
