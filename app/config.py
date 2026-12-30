"""Environment based configuration for the Python-only SilentDL deployment."""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(value: str | None, default: int, minimum: int = 0, maximum: int = 2**31 - 1) -> int:
    try:
        return max(minimum, min(maximum, int(str(value).strip())))
    except (TypeError, ValueError):
        return default


def _float(value: str | None, default: float, minimum: float = 0.0) -> float:
    try:
        return max(minimum, float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _ids(value: str | None) -> tuple[int, ...]:
    if not value:
        return ()
    result: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            result.add(int(part))
    return tuple(sorted(result))


def _validate_worker_url(value: str, field: str) -> None:
    if not value:
        return
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname or ""
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"{field} is invalid") from exc
    if parsed.scheme not in {"http", "https"} or not hostname or parsed.username or parsed.password:
        raise ValueError(f"{field} must be a valid HTTP(S) URL without credentials")
    # Loopback HTTP is useful for local integration tests.  Public worker
    # traffic must use HTTPS because it carries job metadata and a bearer token.
    if parsed.scheme == "http" and hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(f"{field} must use HTTPS for a public worker connection")


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    bot_username: str = ""
    admin_ids: tuple[int, ...] = field(default_factory=tuple)
    allowed_user_ids: tuple[int, ...] = field(default_factory=tuple)
    database_path: Path = field(default_factory=lambda: Path("data/silentdl.db"))
    temp_directory: Path = field(default_factory=lambda: Path(tempfile.gettempdir()) / "silentdl")
    max_file_size_mb: int = 45
    max_concurrent_downloads: int = 2
    max_downloads_per_user: int = 1
    download_timeout: int = 1800
    request_cooldown_sec: float = 3.0
    use_local_bot_api: bool = False
    local_bot_api_url: str = ""
    telegram_api_id: str = ""
    telegram_api_hash: str = ""
    enable_rich_messages: bool = True
    enable_cache: bool = True
    enable_adult_sources: bool = False
    support_username: str = ""
    cookies_file: str = ""
    port: int = 8000
    poll_timeout: int = 30
    log_level: str = "INFO"
    job_ttl_seconds: int = 7200
    save_history: bool = True
    auto_download: bool = False
    # BOT_MODE=main is the normal UpPCoder bot. BOT_MODE=worker runs only the
    # Altare HTTP download/upload worker and never polls Telegram updates.
    bot_mode: str = "main"
    remote_downloads: bool = False
    download_worker_url: str = ""
    worker_api_token: str = ""
    main_api_url: str = ""
    worker_name: str = "altare"

    @property
    def api_base(self) -> str:
        if self.use_local_bot_api:
            return self.local_bot_api_url.rstrip("/")
        return "https://api.telegram.org"

    @property
    def upload_limit_mb(self) -> int:
        # The public Bot API has a 50 MB upload ceiling. A local Bot API server
        # can be configured separately with a larger limit, while respecting
        # the explicitly requested MAX_FILE_SIZE_MB value.
        return min(self.max_file_size_mb, 2000 if self.use_local_bot_api else 50)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        load_dotenv()
        e = os.environ if env is None else env
        database_url = e.get("DATABASE_URL", "").strip()
        database_path = Path(e.get("DATABASE_PATH", "data/silentdl.db")).expanduser()
        if database_url.startswith("sqlite:///"):
            database_path = Path(database_url.removeprefix("sqlite:///")).expanduser()
        elif database_url and not database_url.startswith("sqlite"):
            # PostgreSQL/Redis are deliberately not required by this single-stack
            # UpPCoder build. Refuse to silently ignore a production database URL.
            raise ValueError("This Python-only build uses DATABASE_PATH or sqlite:/// DATABASE_URL")
        local = _bool(e.get("USE_LOCAL_BOT_API"), False)
        max_size = _int(e.get("MAX_FILE_SIZE_MB"), 45, 1, 2000)
        return cls(
            bot_token=e.get("BOT_TOKEN", "").strip(),
            bot_username=e.get("BOT_USERNAME", "").strip().lstrip("@"),
            admin_ids=tuple(sorted(set(_ids(e.get("ADMIN_IDS"))) | set(_ids(e.get("OWNER_ID"))))),
            allowed_user_ids=_ids(e.get("ALLOWED_USER_IDS", "")),
            database_path=database_path,
            temp_directory=Path(e.get("TEMP_DIRECTORY", str(Path(tempfile.gettempdir()) / "silentdl"))).expanduser(),
            max_file_size_mb=max_size,
            max_concurrent_downloads=_int(e.get("MAX_CONCURRENT_DOWNLOADS"), 2, 1, 8),
            max_downloads_per_user=_int(e.get("MAX_DOWNLOADS_PER_USER"), 1, 1, 8),
            download_timeout=_int(e.get("DOWNLOAD_TIMEOUT"), 1800, 30, 86400),
            request_cooldown_sec=_float(e.get("REQUEST_COOLDOWN_SEC"), 3.0, 0.0),
            use_local_bot_api=local,
            local_bot_api_url=e.get("LOCAL_BOT_API_URL", "").strip().rstrip("/"),
            telegram_api_id=e.get("TELEGRAM_API_ID", "").strip(),
            telegram_api_hash=e.get("TELEGRAM_API_HASH", "").strip(),
            enable_rich_messages=_bool(e.get("ENABLE_RICH_MESSAGES"), True),
            enable_cache=_bool(e.get("ENABLE_CACHE"), True),
            enable_adult_sources=_bool(e.get("ENABLE_ADULT_SOURCES"), False),
            support_username=e.get("SUPPORT_USERNAME", "").strip().lstrip("@"),
            cookies_file=e.get("COOKIES_FILE", "").strip(),
            port=_int(e.get("PORT"), 8000, 1, 65535),
            poll_timeout=_int(e.get("POLL_TIMEOUT"), 30, 0, 50),
            log_level=e.get("LOG_LEVEL", "INFO").upper(),
            job_ttl_seconds=_int(e.get("JOB_TTL_SECONDS"), 7200, 60, 86400),
            save_history=_bool(e.get("SAVE_HISTORY"), True),
            auto_download=_bool(e.get("AUTO_DOWNLOAD"), False),
            bot_mode=e.get("BOT_MODE", "main").strip().lower() or "main",
            remote_downloads=_bool(e.get("REMOTE_DOWNLOADS"), False),
            download_worker_url=e.get("DOWNLOAD_WORKER_URL", "").strip().rstrip("/"),
            worker_api_token=e.get("WORKER_API_TOKEN", "").strip(),
            main_api_url=e.get("MAIN_API_URL", "").strip().rstrip("/"),
            worker_name=e.get("WORKER_NAME", "altare").strip()[:80] or "altare",
        )

    def validate(self) -> None:
        if not self.bot_token:
            raise ValueError("BOT_TOKEN is required; create a bot with @BotFather")
        if self.bot_mode not in {"main", "worker"}:
            raise ValueError("BOT_MODE must be main or worker")
        if self.use_local_bot_api and not self.local_bot_api_url:
            raise ValueError("LOCAL_BOT_API_URL is required when USE_LOCAL_BOT_API=true")
        if self.use_local_bot_api and not self.local_bot_api_url.startswith(("http://", "https://")):
            raise ValueError("LOCAL_BOT_API_URL must use HTTP or HTTPS")
        if self.bot_mode == "worker":
            if not self.main_api_url:
                raise ValueError("MAIN_API_URL is required for BOT_MODE=worker")
            _validate_worker_url(self.main_api_url, "MAIN_API_URL")
            if not self.worker_api_token:
                raise ValueError("WORKER_API_TOKEN is required for BOT_MODE=worker")
        if self.remote_downloads:
            if self.bot_mode != "main":
                raise ValueError("REMOTE_DOWNLOADS is only valid on the main server")
            if not self.download_worker_url:
                raise ValueError("DOWNLOAD_WORKER_URL is required when REMOTE_DOWNLOADS=true")
            _validate_worker_url(self.download_worker_url, "DOWNLOAD_WORKER_URL")
            if not self.worker_api_token:
                raise ValueError("WORKER_API_TOKEN is required when REMOTE_DOWNLOADS=true")
        # upload_limit_mb applies the API ceiling; a larger requested value is
        # safely capped instead of making the bot impossible to start.

    def as_public_dict(self) -> dict[str, Any]:
        """Non-secret values suitable for logs and the admin screen."""
        return {
            "database": str(self.database_path),
            "local_bot_api": self.use_local_bot_api,
            "max_file_size_mb": self.upload_limit_mb,
            "max_concurrent_downloads": self.max_concurrent_downloads,
            "rich_messages": self.enable_rich_messages,
            "cache": self.enable_cache,
            "mode": self.bot_mode,
            "remote_downloads": self.remote_downloads,
        }
