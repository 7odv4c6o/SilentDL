from __future__ import annotations

import asyncio
from pathlib import Path

from app.database import Database
from app.models import Job


def test_sqlite_repository_and_atomic_usage(tmp_path: Path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "test.db")
        await db.init()
        await db.upsert_user({"id": 7, "username": "test", "first_name": "Test"})
        settings = await db.update_settings(7, default_quality="720", auto_download=True)
        assert settings.default_quality == "720" and settings.auto_download
        job = Job(id="job123", user_id=7, chat_id=7, url="https://example.com/v")
        await db.create_job(job)
        job.status = "done"
        await db.save_job(job)
        assert (await db.get_job("job123")).status == "done"
        await db.add_history(7, title="Video", url=None, extractor="generic", quality="720", file_size=123)
        assert len(await db.list_history(7)) == 1
        await db.set_cache("key", {"bot_id": "b", "extractor": "e", "video_id": "v", "file_id": "file", "file_type": "video", "options": {}})
        assert (await db.get_cache("key"))["file_id"] == "file"
        await db.record_usage(7, 100)
        await db.record_usage(7, 50)
        user = await db.get_user(7)
        assert user["daily_count"] == 2 and user["total_bytes"] == 150
        await db.set_banned(7, True)
        assert await db.is_banned(7)
        await db.set_banned(7, False)
        assert not await db.is_banned(7)
        await db.clear_cache()
        assert await db.get_cache("key") is None
        assert (await db.stats())["users"] == 1

    asyncio.run(run())
