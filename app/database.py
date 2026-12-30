"""SQLite persistence with short async wrappers around sqlite3.

SQLite is part of Python and works on a single UpPCoder stack.  Each operation
uses a short-lived connection and WAL mode; no PostgreSQL or Redis process is
required.  Heavy operations are never run on the Telegram event loop.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import Job, UserSettings


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = ":memory:" if str(path) == ":memory:" else str(Path(path).expanduser())
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        if self.path != ":memory:":
            connection.execute("PRAGMA journal_mode = WAL")
        return connection

    async def init(self) -> None:
        await asyncio.to_thread(self._init)

    def _init(self) -> None:
        migration = Path(__file__).resolve().parent.parent / "migrations" / "001_initial.sql"
        script = migration.read_text(encoding="utf-8")
        with self._connect() as connection:
            connection.executescript(script)
            connection.execute(
                "INSERT OR REPLACE INTO schema_meta(version, applied_at) VALUES (1, ?)", (_now(),)
            )
            connection.execute("PRAGMA user_version = 1")

    async def upsert_user(self, user: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._upsert_user, user)

    def _upsert_user(self, user: dict[str, Any]) -> dict[str, Any]:
        user_id = int(user["id"])
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO users(user_id, username, first_name, last_name, created_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username=excluded.username, first_name=excluded.first_name,
                    last_name=excluded.last_name, last_seen_at=excluded.last_seen_at
                """,
                (user_id, user.get("username"), user.get("first_name"), user.get("last_name"), now, now),
            )
            connection.execute(
                "INSERT OR IGNORE INTO user_settings(user_id) VALUES (?)", (user_id,)
            )
            connection.execute(
                "INSERT OR IGNORE INTO subscriptions(user_id) VALUES (?)", (user_id,)
            )
            row = connection.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            return dict(row)

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_user, user_id)

    def _get_user(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            return dict(row) if row else None

    async def is_banned(self, user_id: int) -> bool:
        user = await self.get_user(user_id)
        return bool(user and user.get("banned"))

    async def get_settings(self, user_id: int) -> UserSettings:
        def operation() -> dict[str, Any] | None:
            with self._connect() as connection:
                connection.execute("INSERT OR IGNORE INTO user_settings(user_id) VALUES (?)", (user_id,))
                row = connection.execute("SELECT * FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
                return dict(row) if row else None
        row = await asyncio.to_thread(operation)
        return UserSettings.from_row(row, user_id)

    async def update_settings(self, user_id: int, **values: Any) -> UserSettings:
        allowed = {
            "language", "default_quality", "auto_download", "delivery_mode", "audio_format",
            "show_progress", "send_cover", "send_subtitles", "subtitle_language", "save_history", "notify",
        }
        values = {k: v for k, v in values.items() if k in allowed}
        if not values:
            return await self.get_settings(user_id)
        assignments = ", ".join(f"{key}=?" for key in values)
        params = [int(v) if isinstance(v, bool) else v for v in values.values()]

        def operation() -> None:
            with self._connect() as connection:
                connection.execute("INSERT OR IGNORE INTO user_settings(user_id) VALUES (?)", (user_id,))
                connection.execute(f"UPDATE user_settings SET {assignments} WHERE user_id=?", (*params, user_id))
        await asyncio.to_thread(operation)
        return await self.get_settings(user_id)

    async def create_job(self, job: Job) -> None:
        await asyncio.to_thread(self._create_job, job)

    def _create_job(self, job: Job) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO download_jobs(id, user_id, chat_id, status, created_at, updated_at, data_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (job.id, job.user_id, job.chat_id, job.status, job.created_at, job.updated_at, json.dumps(job.public_dict(), ensure_ascii=False)),
            )

    async def save_job(self, job: Job) -> None:
        job.updated_at = time.time()
        await asyncio.to_thread(self._save_job, job)

    def _save_job(self, job: Job) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE download_jobs SET status=?, updated_at=?, data_json=? WHERE id=?",
                (job.status, job.updated_at, json.dumps(job.public_dict(), ensure_ascii=False), job.id),
            )

    async def get_job(self, job_id: str) -> Job | None:
        def operation() -> Job | None:
            with self._connect() as connection:
                row = connection.execute("SELECT data_json FROM download_jobs WHERE id=?", (job_id,)).fetchone()
                return Job.from_dict(json.loads(row["data_json"])) if row else None
        return await asyncio.to_thread(operation)

    async def list_jobs(self, statuses: Iterable[str] | None = None) -> list[Job]:
        def operation() -> list[Job]:
            with self._connect() as connection:
                if statuses is None:
                    rows = connection.execute("SELECT data_json FROM download_jobs").fetchall()
                else:
                    status_list = list(statuses)
                    if not status_list:
                        return []
                    placeholders = ",".join("?" for _ in status_list)
                    rows = connection.execute(
                        f"SELECT data_json FROM download_jobs WHERE status IN ({placeholders})", status_list
                    ).fetchall()
                return [Job.from_dict(json.loads(row["data_json"])) for row in rows]
        return await asyncio.to_thread(operation)

    async def delete_job(self, job_id: str) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute("DELETE FROM download_jobs WHERE id=?", (job_id,))
        await asyncio.to_thread(operation)

    async def add_history(
        self,
        user_id: int,
        *,
        title: str,
        url: str | None,
        extractor: str,
        quality: str,
        file_size: int,
        file_id: str = "",
    ) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO download_history(user_id, title, url, extractor, quality, file_size, file_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, title[:300], url, extractor[:100], quality[:50], file_size, file_id or None, _now()),
                )
        await asyncio.to_thread(operation)

    async def list_history(self, user_id: int, limit: int = 8) -> list[dict[str, Any]]:
        def operation() -> list[dict[str, Any]]:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT * FROM download_history WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)
                ).fetchall()
                return [dict(row) for row in rows]
        return await asyncio.to_thread(operation)

    async def clear_history(self, user_id: int) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute("DELETE FROM download_history WHERE user_id=?", (user_id,))
        await asyncio.to_thread(operation)

    async def get_cache(self, key: str) -> dict[str, Any] | None:
        def operation() -> dict[str, Any] | None:
            with self._connect() as connection:
                row = connection.execute("SELECT * FROM download_cache WHERE cache_key=?", (key,)).fetchone()
                return dict(row) if row else None
        return await asyncio.to_thread(operation)

    async def set_cache(self, key: str, value: dict[str, Any]) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT OR REPLACE INTO download_cache
                    (cache_key, bot_id, extractor, video_id, file_id, file_type, options_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key, value["bot_id"], value["extractor"], value["video_id"], value["file_id"],
                        value["file_type"], json.dumps(value.get("options", {}), ensure_ascii=False), _now(),
                    ),
                )
        await asyncio.to_thread(operation)

    async def delete_cache(self, key: str) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute("DELETE FROM download_cache WHERE cache_key=?", (key,))
        await asyncio.to_thread(operation)

    async def clear_cache(self) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute("DELETE FROM download_cache")
        await asyncio.to_thread(operation)

    async def list_errors(self, limit: int = 20) -> list[dict[str, Any]]:
        def operation() -> list[dict[str, Any]]:
            with self._connect() as connection:
                rows = connection.execute("SELECT * FROM error_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
                return [dict(row) for row in rows]
        return await asyncio.to_thread(operation)

    async def record_usage(self, user_id: int, size_bytes: int) -> dict[str, Any]:
        """Atomically increment daily and lifetime counters."""
        def operation() -> dict[str, Any]:
            today = _today()
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """
                    INSERT INTO daily_usage(user_id, usage_date, download_count, bytes) VALUES (?, ?, 1, ?)
                    ON CONFLICT(user_id, usage_date) DO UPDATE SET
                        download_count=download_count+1, bytes=bytes+excluded.bytes
                    """,
                    (user_id, today, size_bytes),
                )
                connection.execute(
                    """
                    UPDATE users SET
                        daily_count=CASE WHEN usage_date=? THEN daily_count+1 ELSE 1 END,
                        daily_bytes=CASE WHEN usage_date=? THEN daily_bytes+? ELSE ? END,
                        total_bytes=total_bytes+?, usage_date=?
                    WHERE user_id=?
                    """,
                    (today, today, size_bytes, size_bytes, size_bytes, today, user_id),
                )
                row = connection.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
                return dict(row) if row else {}
        return await asyncio.to_thread(operation)

    async def stats(self) -> dict[str, Any]:
        def operation() -> dict[str, Any]:
            today = _today()
            with self._connect() as connection:
                def one(query: str, params: tuple[Any, ...] = ()) -> int:
                    row = connection.execute(query, params).fetchone()
                    return int(row[0] or 0) if row else 0
                return {
                    "users": one("SELECT COUNT(*) FROM users"),
                    "active_today": one("SELECT COUNT(DISTINCT user_id) FROM daily_usage WHERE usage_date=?", (today,)),
                    "downloads_today": one("SELECT COALESCE(SUM(download_count),0) FROM daily_usage WHERE usage_date=?", (today,)),
                    "bytes_today": one("SELECT COALESCE(SUM(bytes),0) FROM daily_usage WHERE usage_date=?", (today,)),
                    "active_jobs": one("SELECT COUNT(*) FROM download_jobs WHERE status IN ('probing','queued','downloading','uploading')"),
                    "waiting_jobs": one("SELECT COUNT(*) FROM download_jobs WHERE status='waiting_quality'"),
                    "vip_users": one(
                        "SELECT COUNT(*) FROM subscriptions WHERE plan='vip' AND (expires_at IS NULL OR expires_at>?)",
                        (_now(),),
                    ),
                    "failed": one("SELECT COUNT(*) FROM download_jobs WHERE status='error'"),
                }
        return await asyncio.to_thread(operation)

    async def list_users(self, limit: int = 12, query: str = "") -> list[dict[str, Any]]:
        def operation() -> list[dict[str, Any]]:
            with self._connect() as connection:
                if query:
                    rows = connection.execute(
                        """
                        SELECT * FROM users WHERE user_id LIKE ? OR username LIKE ? OR first_name LIKE ?
                        ORDER BY last_seen_at DESC LIMIT ?
                        """,
                        (f"%{query}%", f"%{query}%", f"%{query}%", limit),
                    ).fetchall()
                else:
                    rows = connection.execute("SELECT * FROM users ORDER BY last_seen_at DESC LIMIT ?", (limit,)).fetchall()
                return [dict(row) for row in rows]
        return await asyncio.to_thread(operation)

    async def set_banned(self, user_id: int, banned: bool, reason: str = "") -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute("UPDATE users SET banned=? WHERE user_id=?", (int(banned), user_id))
                if banned:
                    connection.execute(
                        "INSERT OR REPLACE INTO banned_users(user_id, reason, created_at) VALUES (?, ?, ?)",
                        (user_id, reason, _now()),
                    )
                else:
                    connection.execute("DELETE FROM banned_users WHERE user_id=?", (user_id,))
        await asyncio.to_thread(operation)

    async def get_setting(self, key: str, default: str = "") -> str:
        def operation() -> str:
            with self._connect() as connection:
                row = connection.execute("SELECT value FROM bot_settings WHERE key=?", (key,)).fetchone()
                return row["value"] if row else default
        return await asyncio.to_thread(operation)

    async def set_setting(self, key: str, value: str) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO bot_settings(key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, _now()),
                )
        await asyncio.to_thread(operation)

    async def log_error(self, user_id: int | None, message: str) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO error_logs(user_id, message, created_at) VALUES (?, ?, ?)",
                    (user_id, message[:1000], _now()),
                )
        await asyncio.to_thread(operation)

    async def log_admin(self, admin_id: int, action: str, target: str = "") -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO admin_logs(admin_id, action, target, created_at) VALUES (?, ?, ?, ?)",
                    (admin_id, action[:100], target[:200], _now()),
                )
        await asyncio.to_thread(operation)

    async def delete_user(self, user_id: int) -> None:
        def operation() -> None:
            with self._connect() as connection:
                connection.execute("DELETE FROM users WHERE user_id=?", (user_id,))
        await asyncio.to_thread(operation)
