from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path

import pytest

from app.bot import SilentDLBot
from app.config import Settings
from app.models import DownloadResult, FormatOption, Job, UserSettings, VideoMetadata
from app.worker import AltareWorker
from app.worker_common import WorkerAPIError, safe_worker_message, worker_authorized


class FakeMainClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.closed = False

    async def request(self, method: str, path: str, payload: dict | None = None) -> dict:
        self.calls.append((method, path, payload or {}))
        if method == "GET":
            return {"status": "downloading", "cancel_requested": False}
        return {"ok": True}

    async def close(self) -> None:
        self.closed = True


class FakeTelegram:
    def __init__(self) -> None:
        self.videos: list[tuple[Path, dict]] = []

    async def send_video_file(self, chat_id: int, source: Path, filename: str, **kwargs) -> dict:
        assert Path(source).is_file()
        self.videos.append((Path(source), kwargs))
        return {"video": {"file_id": "remote-video-id"}}

    async def close(self) -> None:
        return None


class FakeDownloadEngine:
    async def download_async(self, url: str, outdir: Path, option: FormatOption, **kwargs) -> DownloadResult:
        path = outdir / "video.mp4"
        path.write_bytes(b"remote test video")
        return DownloadResult(
            path=path, filename="video.mp4", title="Remote video", extractor="Generic",
            duration=2, width=640, height=360, size_bytes=path.stat().st_size, quality="360",
        )


def make_option() -> FormatOption:
    return FormatOption(
        selector="mp4", label="360p • MP4", format_id="mp4", quality="360",
        height=360, width=640, size_bytes=100,
    )


def make_metadata(url: str, option: FormatOption) -> VideoMetadata:
    return VideoMetadata(
        url=url, video_id="video-1", title="Remote video", extractor="Generic",
        duration=2, width=640, height=360, formats=[option],
    )


def test_worker_auth_and_configuration() -> None:
    assert worker_authorized({"Authorization": "Bearer secret"}, "secret")
    assert not worker_authorized({"Authorization": "Bearer wrong"}, "secret")
    assert safe_worker_message("token=secret") == "[redacted]"
    Settings(
        bot_token="token", bot_mode="worker", main_api_url="https://main.example",
        worker_api_token="secret",
    ).validate()
    with pytest.raises(ValueError):
        Settings(bot_token="token", remote_downloads=True).validate()
    with pytest.raises(ValueError):
        Settings(
            bot_token="token", remote_downloads=True,
            download_worker_url="http://altare.example", worker_api_token="secret",
        ).validate()


def test_altare_downloads_uploads_and_reports(tmp_path: Path) -> None:
    async def run() -> None:
        settings = Settings(
            bot_token="token", bot_mode="worker", main_api_url="https://main.example",
            worker_api_token="secret", database_path=tmp_path / "worker.db",
            temp_directory=tmp_path / "tmp", max_file_size_mb=5,
        )
        worker = AltareWorker(settings)
        await worker.main_client.close()
        await worker.telegram.close()
        main_client = FakeMainClient()
        telegram = FakeTelegram()
        worker.main_client = main_client
        worker.telegram = telegram
        worker.downloader = FakeDownloadEngine()
        option = make_option()
        metadata = make_metadata("https://example.com/video", option)
        job = Job(
            id="job_1", user_id=1, chat_id=1, url=metadata.url, status="downloading",
            selected=asdict(option), remote=True, worker_id="altare",
        )
        accepted = await worker.handle_download({
            "job": job.public_dict(), "metadata": asdict(metadata),
            "settings": UserSettings(user_id=1).to_dict(),
        })
        assert accepted["accepted"] is True
        for _ in range(100):
            if any(path.endswith("/complete") for _, path, _ in main_client.calls):
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError(main_client.calls)
        complete = next(payload for _, path, payload in main_client.calls if path.endswith("/complete"))
        assert complete["response"]["video"]["file_id"] == "remote-video-id"
        assert "path" not in complete["result"]
        assert complete["cleaned"] is True
        assert len(telegram.videos) == 1
        assert not list(settings.temp_directory.iterdir())
        await worker.stop()

    asyncio.run(run())


class FakeBotAPI:
    def __init__(self) -> None:
        self.next_id = 1

    async def send_rich(self, chat_id, screen):
        value = self.next_id
        self.next_id += 1
        return {"message_id": value}

    async def edit_rich(self, *args):
        return {"message_id": 1}

    async def send_photo(self, *args, **kwargs):
        return {"photo": {"file_id": "photo"}}

    async def close(self) -> None:
        return None


class FakeWorkerClient:
    def __init__(self) -> None:
        self.payload = None

    async def request(self, method: str, path: str, payload: dict | None = None) -> dict:
        self.payload = payload
        return {"accepted": True, "job_id": payload["job"]["id"]}

    async def close(self) -> None:
        return None


def test_remote_cancel_flag_and_callback(tmp_path: Path) -> None:
    async def run() -> None:
        settings = Settings(
            bot_token="token", database_path=tmp_path / "cancel.db", temp_directory=tmp_path / "tmp",
            remote_downloads=True, download_worker_url="https://altare.example",
            worker_api_token="secret", max_file_size_mb=5,
        )
        bot = SilentDLBot(settings)
        await bot.db.init()
        await bot.api.close()
        bot.api = FakeBotAPI()
        await bot.db.upsert_user({"id": 1, "first_name": "Test"})
        option = make_option()
        job = Job(
            id="job_3", user_id=1, chat_id=1, url="https://example.com/video",
            status="downloading", selected=asdict(option), remote=True, worker_id="altare",
        )
        bot._register(job)
        await bot.db.create_job(job)
        await bot._request_cancel(job)
        assert job.cancel_requested is True and job.status == "downloading"
        headers = {"Authorization": "Bearer secret"}
        state = await bot.handle_worker_api("/api/v1/worker/job/job_3", {}, headers)
        assert state["cancel_requested"] is True
        await bot.handle_worker_api("/api/v1/worker/cancelled", {"job_id": job.id}, headers)
        assert job.status == "cancelled"
        await bot.stop()

    asyncio.run(run())


def test_main_remote_dispatch_and_idempotent_completion(tmp_path: Path) -> None:
    async def run() -> None:
        settings = Settings(
            bot_token="token", database_path=tmp_path / "main.db", temp_directory=tmp_path / "tmp",
            remote_downloads=True, download_worker_url="https://altare.example",
            worker_api_token="secret", worker_name="altare", max_file_size_mb=5,
        )
        bot = SilentDLBot(settings)
        await bot.db.init()
        await bot.api.close()
        bot.api = FakeBotAPI()
        bot.worker_client = FakeWorkerClient()
        bot.bot_id = "42"
        await bot.db.upsert_user({"id": 1, "first_name": "Test"})
        option = make_option()
        metadata = make_metadata("https://example.com/video", option)
        job = Job(
            id="job_2", user_id=1, chat_id=1, url=metadata.url, status="queued",
            selected=asdict(option), metadata=metadata.public_dict(),
        )
        bot._register(job)
        bot.metadata_cache[job.id] = metadata
        await bot.db.create_job(job)
        await bot._dispatch_remote(job, metadata, await bot.db.get_settings(1))
        assert job.remote is True and job.status == "downloading"
        assert bot.worker_client.payload["metadata"]["title"] == "Remote video"
        complete = {
            "job_id": job.id, "worker_id": "altare",
            "result": {
                "filename": "video.mp4", "title": "Remote video", "extractor": "Generic",
                "duration": 2, "width": 640, "height": 360, "size_bytes": 100, "quality": "360",
            },
            "response": {"video": {"file_id": "remote-video-id"}}, "cleaned": True,
        }
        headers = {"Authorization": "Bearer secret"}
        await bot.handle_worker_api("/api/v1/worker/complete", complete, headers)
        assert job.status == "done"
        await bot.handle_worker_api("/api/v1/worker/complete", complete, headers)
        assert len(await bot.db.list_history(1)) == 1
        with pytest.raises(WorkerAPIError) as error:
            await bot.handle_worker_api("/api/v1/worker/complete", complete, {"Authorization": "Bearer bad"})
        assert error.value.status_code == 401
        await bot.stop()

    asyncio.run(run())
