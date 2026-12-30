from __future__ import annotations

import asyncio
from pathlib import Path

from app.bot import SilentDLBot
from app.config import Settings
from app.models import DownloadResult, FormatOption, VideoMetadata
import app.bot as bot_module


class FakeAPI:
    def __init__(self) -> None:
        self.sent = []
        self.edited = []
        self.videos = []
        self.next_id = 1

    async def send_rich(self, chat_id, screen):
        self.sent.append((chat_id, screen))
        message_id = self.next_id
        self.next_id += 1
        return {"message_id": message_id}

    async def edit_rich(self, chat_id, message_id, screen):
        self.edited.append((chat_id, message_id, screen))
        return {"message_id": message_id}

    async def answer_callback(self, *args, **kwargs):
        return None

    async def send_video_file(self, chat_id, source, *args, **kwargs):
        self.videos.append((chat_id, source, kwargs))
        return {"video": {"file_id": "video_file_1"}}

    async def send_document(self, *args, **kwargs):
        return {"document": {"file_id": "document_file_1"}}

    async def send_audio(self, *args, **kwargs):
        return {"audio": {"file_id": "audio_file_1"}}

    async def send_photo(self, *args, **kwargs):
        return {"photo": {"file_id": "photo_file_1"}}

    async def close(self):
        return None


class FakeDownloader:
    def __init__(self) -> None:
        self.download_calls = 0

    async def probe_async(self, url):
        option = FormatOption(
            selector="mp4", label="360p • MP4", format_id="mp4", quality="360",
            height=360, width=640, size_bytes=1000,
        )
        return VideoMetadata(
            url=url, video_id="video-1", title="Test <video>", extractor="Generic",
            duration=2, width=640, height=360, formats=[option],
        )

    async def download_async(self, url, outdir, option, **kwargs):
        self.download_calls += 1
        path = outdir / "video.mp4"
        path.write_bytes(b"fake but nonempty video")
        return DownloadResult(
            path=path, filename="video.mp4", title="Test <video>", extractor="Generic",
            duration=2, width=640, height=360, size_bytes=path.stat().st_size, quality="360",
        )


def make_bot(tmp_path: Path) -> SilentDLBot:
    settings = Settings(
        bot_token="test", database_path=tmp_path / "bot.db", temp_directory=tmp_path / "tmp",
        admin_ids=(1,), allowed_user_ids=(1, 2), request_cooldown_sec=0, max_file_size_mb=5,
    )
    return SilentDLBot(settings)


def message(user_id: int, text: str, message_id: int = 10) -> dict:
    return {
        "message_id": message_id, "from": {"id": user_id, "first_name": "Test"},
        "chat": {"id": user_id, "type": "private"}, "text": text,
    }


def callback(user_id: int, job, data: str) -> dict:
    return {
        "id": "callback-1", "from": {"id": user_id, "first_name": "Test"},
        "message": {"message_id": job.message_id, "chat": {"id": job.chat_id}}, "data": data,
    }


def test_bot_end_to_end_cache_and_ownership(tmp_path: Path, monkeypatch) -> None:
    async def run() -> None:
        async def no_dns(url, allow_adult=False):
            return url
        monkeypatch.setattr(bot_module, "validate_url_async", no_dns)
        bot = make_bot(tmp_path)
        await bot.db.init()
        await bot.api.close()
        api = FakeAPI()
        downloader = FakeDownloader()
        bot.api = api
        bot.downloader = downloader
        bot.bot_id = "42"

        await bot.handle_message(message(1, "/start"))
        assert len(api.sent) == 1
        await bot.handle_message(message(2, "https://example.com/video"))
        job = next(iter(bot.jobs.values()))
        await bot.probe_job(job.id)
        assert job.status == "waiting_quality"
        await bot.handle_callback(callback(1, job, f"fmt:{job.id}:0"))
        # The previous job belongs to user 2; user 1 cannot select it.
        assert job.selected is None
        await bot.handle_callback(callback(2, job, f"fmt:{job.id}:0"))
        assert job.selected is not None
        await bot.download_job(job.id)
        assert job.status == "done"
        assert len(api.videos) == 1
        assert not list(bot.settings.temp_directory.iterdir())
        assert len(await bot.db.list_history(2)) == 1

        # A second request for the same public metadata uses file_id cache.
        await bot.handle_message(message(2, "https://example.com/video", message_id=20))
        second = next(x for x in bot.jobs.values() if x.id != job.id)
        await bot.probe_job(second.id)
        await bot.handle_callback(callback(2, second, f"fmt:{second.id}:0"))
        await bot.download_job(second.id)
        assert second.status == "done"
        assert downloader.download_calls == 1
        assert len(api.videos) == 2
        await bot.api.close()

    asyncio.run(run())


def test_main_startup_smoke(tmp_path: Path, monkeypatch) -> None:
    events: list[str] = []

    class FakeBot:
        def __init__(self, settings: Settings) -> None:
            self.stopping = asyncio.Event()
            self.stopping.set()

        async def run(self) -> None:
            events.append("run")

        async def stop(self) -> None:
            events.append("stop")

    monkeypatch.setattr(bot_module, "SilentDLBot", FakeBot)
    settings = Settings(
        bot_token="test",
        database_path=tmp_path / "startup.db",
        temp_directory=tmp_path / "tmp",
    )
    asyncio.run(bot_module.main(settings))
    assert events == ["run"]
