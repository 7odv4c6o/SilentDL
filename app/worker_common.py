"""Authenticated HTTP protocol shared by the main bot and download workers.

The protocol intentionally contains no database credentials and no media file
bytes.  A worker downloads and uploads its own file, then reports a small JSON
result to the main server.  SQLite remains on the main server.
"""
from __future__ import annotations

import hmac
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx


class WorkerAPIError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def worker_authorized(headers: Mapping[str, str], expected_token: str) -> bool:
    if not expected_token:
        return False
    supplied = headers.get("Authorization") or headers.get("authorization") or ""
    return hmac.compare_digest(supplied, f"Bearer {expected_token}")


def safe_worker_message(value: Any, limit: int = 500) -> str:
    text = re.sub(r"https?://\S+", "[link removed]", str(value or ""))
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = text.replace("\r", " ").replace("\n", " ")
    if any(word in text.lower() for word in ("token", "signature", "bearer", "password", "secret")):
        return "[redacted]"
    return text[:limit]


class WorkerHttpClient:
    """Small JSON client; it never retries a delivery automatically."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 20) -> None:
        try:
            parsed = urlsplit(base_url)
            hostname = parsed.hostname or ""
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("worker API URL is invalid") from exc
        if parsed.scheme not in {"http", "https"} or not hostname or parsed.username or parsed.password:
            raise ValueError("worker API URL must use HTTP(S) without credentials")
        if parsed.scheme == "http" and hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("public worker API URLs must use HTTPS")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    async def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        response = await self._client.request(
            method,
            self.base_url + path,
            json=payload,
            timeout=120 if path == "/api/v1/probe" else self._client.timeout,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        if response.status_code >= 400:
            # Do not forward a remote response body: it can contain internals or
            # signed URLs.  The status code is enough for controlled handling.
            raise WorkerAPIError(response.status_code, "worker API rejected the request")
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError as exc:
            raise WorkerAPIError(502, "worker API returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise WorkerAPIError(502, "worker API returned an invalid response")
        return data

    async def close(self) -> None:
        await self._client.aclose()
