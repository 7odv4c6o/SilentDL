"""Input and network safety helpers.

The bot validates the user supplied page URL before handing it to yt-dlp.  A
production deployment should additionally isolate the worker network (for
example with egress firewall rules), because extractor-specific HLS/DASH
requests are made inside yt-dlp rather than by this module.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx


class SafeMessage(Exception):
    """Only for locally curated messages, never raw upstream errors."""


class UnsafeURLError(ValueError):
    pass


_ADULT_HOSTS = {
    "pornhub.com", "xvideos.com", "xhamster.com", "xnxx.com", "xvideo.com",
    "redtube.com", "youporn.com", "spankbang.com", "tube8.com",
}
_CONTROL_RE = re.compile(r"[\x00-\x20\x7f]")


def _local_host_blocked(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host in {"localhost", "metadata.google.internal"} or host.endswith((".local", ".internal", ".home.arpa"))


def _adult_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in _ADULT_HOSTS)


def _host_is_blocked(host: str) -> bool:
    return _local_host_blocked(host) or _adult_host(host)


def _ip_is_blocked(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return True
    return not ip.is_global or any(
        (
            ip.is_private,
            ip.is_loopback,
            ip.is_link_local,
            ip.is_multicast,
            ip.is_reserved,
            ip.is_unspecified,
        )
    )


def url_syntax(raw: str, *, allow_adult: bool = False) -> str:
    """Validate without doing DNS; useful for tests and callback validation."""
    if not isinstance(raw, str) or not raw or len(raw) > 2048:
        raise UnsafeURLError("لینک خالی یا بیش از حد طولانی است")
    if _CONTROL_RE.search(raw) or "\\" in raw:
        raise UnsafeURLError("لینک شامل کاراکتر غیرمجاز است")
    raw = raw.strip().strip("<>")
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise UnsafeURLError("ساختار لینک معتبر نیست") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise UnsafeURLError("فقط لینک HTTP یا HTTPS پشتیبانی می‌شود")
    if parsed.username or parsed.password:
        raise UnsafeURLError("لینک نباید شامل نام کاربری یا رمز عبور باشد")
    try:
        host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except (UnicodeError, ValueError) as exc:
        raise UnsafeURLError("نام دامنه معتبر نیست") from exc
    if _local_host_blocked(host):
        raise UnsafeURLError("دسترسی به میزبان‌های داخلی مجاز نیست")
    if _adult_host(host) and not allow_adult:
        raise UnsafeURLError("این منبع در تنظیمات غیرفعال است. مدیر باید ENABLE_ADULT_SOURCES را روی ربات و در صورت استفاده روی Worker بررسی کند.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if _ip_is_blocked(host):
            raise UnsafeURLError("دسترسی به آدرس‌های داخلی مجاز نیست")
    # Reject malformed ports instead of letting a library interpret them later.
    try:
        _ = parsed.port
    except ValueError as exc:
        raise UnsafeURLError("پورت لینک معتبر نیست") from exc
    return raw


def _resolve_and_check(raw: str, *, allow_adult: bool = False) -> str:
    checked = url_syntax(raw, allow_adult=allow_adult)
    host = (urlsplit(checked).hostname or "").encode("idna").decode("ascii")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _ip_is_blocked(str(literal)):
            raise UnsafeURLError("دسترسی به IP داخلی مجاز نیست")
        return checked
    try:
        addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError("دامنه قابل حل نیست") from exc
    if not addresses:
        raise UnsafeURLError("دامنه آدرس ندارد")
    # Reject if any answer is internal; this avoids a rebinding/round-robin hole.
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address[4][0].split("%", 1)[0])
        except ValueError as exc:
            raise UnsafeURLError("آدرس DNS معتبر نیست") from exc
        if _ip_is_blocked(str(ip)):
            raise UnsafeURLError("دامنه به شبکه داخلی یا غیرعمومی متصل است")
    return checked


def validate_url(raw: str, *, allow_adult: bool = False) -> str:
    """Validate syntax and every current DNS answer (blocking DNS call)."""
    return _resolve_and_check(raw, allow_adult=allow_adult)


async def validate_url_async(raw: str, *, allow_adult: bool = False) -> str:
    return await asyncio.to_thread(_resolve_and_check, raw, allow_adult=allow_adult)


def validate_redirect(current: str, location: str, *, allow_adult: bool = False) -> str:
    target = urljoin(current, location)
    return url_syntax(target, allow_adult=allow_adult)


def safe_filename(value: str, fallback: str = "file") -> str:
    """Create a filename without allowing path separators or traversal."""
    value = re.sub(r"[^\w .-]+", "", value or "", flags=re.UNICODE).strip(" .")
    value = re.sub(r"\s+", "_", value)[:80]
    return value or fallback


def safe_output_path(directory: Path, filename: str) -> Path:
    root = directory.resolve()
    target = (root / safe_filename(filename)).resolve()
    if root not in target.parents and target != root:
        raise UnsafeURLError("مسیر خروجی نامعتبر است")
    return target


async def download_public_file(
    url: str,
    destination: Path,
    *,
    max_bytes: int = 20 * 1024 * 1024,
    allow_adult: bool = False,
    client: httpx.AsyncClient | None = None,
) -> Path:
    """Download a thumbnail/subtitle with redirect and size checks.

    This helper is used for metadata files, not as a replacement for yt-dlp's
    extractor network stack.  No response is written before its size is known.
    """
    current = await validate_url_async(url, allow_adult=allow_adult)
    owns_client = client is None
    http = client or httpx.AsyncClient(follow_redirects=False, timeout=30)
    partial = destination.with_name(destination.name + ".part")
    try:
        for _ in range(4):
            async with http.stream("GET", current) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise UnsafeURLError("Redirect بدون مقصد است")
                    current = await validate_url_async(
                        validate_redirect(current, location, allow_adult=allow_adult),
                        allow_adult=allow_adult,
                    )
                    continue
                response.raise_for_status()
                length = int(response.headers.get("content-length", "0") or 0)
                if length > max_bytes:
                    raise UnsafeURLError("فایل metadata از حد مجاز بزرگ‌تر است")
                destination.parent.mkdir(parents=True, exist_ok=True)
                total = 0
                with partial.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise UnsafeURLError("فایل metadata از حد مجاز بزرگ‌تر است")
                        handle.write(chunk)
                partial.replace(destination)
                return destination
        raise UnsafeURLError("تعداد Redirectها زیاد است")
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    finally:
        if owns_client:
            await http.aclose()


def adult_url(raw: str) -> bool:
    try:
        host = (urlsplit(raw).hostname or "").lower()
    except ValueError:
        return False
    return _host_is_blocked(host)


def public_error(exc: Exception) -> str:
    """Never expose a token, signed URL, stack trace, or raw server response."""
    if isinstance(exc, (SafeMessage, UnsafeURLError)):
        return str(exc)
    text = str(exc).lower()
    if "certificate_verify_failed" in text or "certificate verify failed" in text:
        return "گواهی TLS منبع تأیید نشد. ساعت و گواهی‌های CA سرور را بررسی کنید."
    if "not a bot" in text or "not a robot" in text:
        return "سایت برای درخواست سرور تأیید انسانی می‌خواهد."
    if any(x in text for x in ("javascript runtime", "challenge solving", "signature extraction", "n challenge")):
        return "اجرای جاوااسکریپت منبع ناموفق بود. نصب Deno و yt-dlp-ejs را بررسی کنید."
    if "requested format" in text:
        return "کیفیت انتخابی دیگر در دسترس نیست. لینک را دوباره بررسی کنید."
    if "ffmpeg" in text:
        return "پردازش رسانه ناموفق بود. نصب FFmpeg را بررسی کنید."
    if any(word in text for word in ("private", "sign in", "login", "age-restricted", "age restricted", "drm")):
        return "ویدیو خصوصی است یا برای مشاهده به ورود/مجوز نیاز دارد."
    if any(word in text for word in ("404", "not found", "deleted", "unavailable")):
        return "ویدیو پیدا نشد یا از منبع حذف شده است."
    if any(word in text for word in ("403", "forbidden", "rate limit", "429")):
        return "سایت منبع درخواست را محدود یا رد کرده است؛ کمی بعد تلاش کنید."
    if any(word in text for word in ("timeout", "network", "connection")):
        return "ارتباط با سایت منبع برقرار نشد؛ لطفاً دوباره تلاش کنید."
    return "دریافت ویدیو از این لینک ممکن نشد. لینک یا دسترسی منبع را بررسی کنید."


def sanitize_log_value(value: Any, limit: int = 200) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ")
    # Signed URLs and tokens must never be written to logs.
    if "http" in text or "token" in text.lower() or "signature" in text.lower():
        return "[redacted]"
    return text[:limit]
