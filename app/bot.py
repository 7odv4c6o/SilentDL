"""SilentDL asynchronous long-polling bot and download state machine."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import shutil
import tempfile
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from pathlib import Path
from typing import Any

from .config import Settings
from .database import Database
from .downloader import scoped_engine, DownloadCancelled, Downloader, ExtractionError, FileTooLarge
from .logging_utils import configure_logging
from .models import DownloadResult, FormatOption, Job, UserSettings, VideoMetadata
from .rich_ui import Button, RichMessageBuilder as ui, Screen, button, esc
from .screens import (
    admin_errors_screen,
    admin_screen,
    admin_users_screen,
    audio_codec_screen,
    audio_screen,
    confirm_screen,
    error_screen,
    help_screen,
    history_screen,
    home_screen,
    profile_screen,
    prompt_screen,
    preferred_format,
    quality_screen,
    settings_screen,
    sites_screen,
    status_screen,
    subtitle_screen,
    clip_time_screen,
    result_screen,
    size_text,
)
from .security import public_error, sanitize_log_value, url_syntax, validate_url_async
from .telegram import TelegramClient, TelegramError
from .worker_common import WorkerAPIError, WorkerHttpClient, safe_worker_message, worker_authorized

log = logging.getLogger("silentdl.bot")
_ACTIVE = {"probing", "waiting_quality", "queued", "downloading", "uploading"}
_TERMINAL = {"done", "cancelled", "error"}


def clear_dir(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for child in directory.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        return not any(directory.iterdir())
    except OSError:
        log.warning("temporary directory cleanup failed")
        return False


def sweep_stale_temp(directory: Path, max_age_sec: int = 3600) -> None:
    if not directory.exists():
        return
    now = time.time()
    for entry in directory.iterdir():
        try:
            if entry.is_dir() and now - entry.stat().st_mtime > max_age_sec:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass


def parse_timestamp(value: str) -> float | None:
    value = value.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value)
    parts = value.split(":")
    if not 2 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+", x) for x in parts):
        return None
    numbers = [int(x) for x in parts]
    if len(numbers) == 2:
        minutes, seconds = numbers
        hours = 0
    else:
        hours, minutes, seconds = numbers
    if minutes >= 60 or seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


class SilentDLBot:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.api = TelegramClient(
            settings.bot_token,
            api_base=settings.api_base,
            enable_rich=settings.enable_rich_messages,
        )
        self.db = Database(settings.database_path)
        self.downloader = Downloader(
            max_file_size_mb=settings.upload_limit_mb,
            cookies_file=settings.cookies_file,
            allow_adult=settings.enable_adult_sources,
            download_timeout=settings.download_timeout,
        )
        self.downloader.recheck_dns = True
        self.settings.temp_directory.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.metadata_cache: dict[str, VideoMetadata] = {}
        self.user_jobs: dict[int, set[str]] = {}
        self.pending_clip: dict[int, dict[str, Any]] = {}
        self.last_request: dict[int, float] = {}
        self.probe_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=50)
        self.download_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=50)
        self.workers: list[asyncio.Task[Any]] = []
        self.progress_last: dict[str, float] = {}
        self.cache_locks: dict[str, asyncio.Lock] = {}
        self.offset: int | None = None
        self.last_purge = 0.0
        self.bot_id = ""
        self.maintenance = False
        self.stopping = asyncio.Event()
        self.health_server: ThreadingHTTPServer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.worker_client = (
            WorkerHttpClient(settings.download_worker_url, settings.worker_api_token)
            if settings.remote_downloads and settings.download_worker_url.startswith(("http://", "https://")) and settings.worker_api_token else None
        )
        self.remote_locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------
    # Lifecycle and small helpers
    # ------------------------------------------------------------------
    def is_admin(self, user_id: int) -> bool:
        return user_id in self.settings.admin_ids

    async def can_use(self, user_id: int) -> bool:
        if self.maintenance and not self.is_admin(user_id):
            return False
        if self.is_admin(user_id):
            return True
        if self.settings.allowed_user_ids and user_id not in self.settings.allowed_user_ids:
            return False
        return not await self.db.is_banned(user_id)

    async def _ensure_user(self, user: dict[str, Any]) -> dict[str, Any]:
        await self.db.upsert_user(user)
        return await self.db.get_user(int(user["id"])) or user

    async def _send(self, chat_id: int, screen: Screen) -> int | None:
        result = await self.api.send_rich(chat_id, screen)
        return result.get("message_id") if isinstance(result, dict) else None

    async def _edit(self, chat_id: int, message_id: int, screen: Screen) -> None:
        try:
            await self.api.edit_rich(chat_id, message_id, screen)
        except TelegramError as exc:
            if "not modified" not in exc.description.lower():
                raise

    async def _edit_callback(self, callback: dict[str, Any], screen: Screen) -> None:
        message = callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        if chat_id and message_id:
            await self._edit(int(chat_id), int(message_id), screen)
        elif chat_id:
            await self._send(int(chat_id), screen)

    async def _edit_job(self, job: Job, screen: Screen) -> None:
        if job.message_id:
            await self._edit(job.chat_id, job.message_id, screen)
        else:
            job.message_id = await self._send(job.chat_id, screen)
        await self.db.save_job(job)

    async def _answer(self, callback_id: str, text: str = "") -> None:
        try:
            await self.api.answer_callback(callback_id, text)
        except TelegramError:
            # Callback expiry/network errors must not break the update loop.
            log.warning("answerCallbackQuery failed")

    def _register(self, job: Job) -> None:
        self.jobs[job.id] = job
        self.user_jobs.setdefault(job.user_id, set()).add(job.id)

    def _unregister(self, job: Job) -> None:
        ids = self.user_jobs.get(job.user_id)
        if ids:
            ids.discard(job.id)
            if not ids:
                self.user_jobs.pop(job.user_id, None)

    async def _get_job(self, job_id: str, user_id: int | None = None, *, expire: bool = True) -> Job | None:
        job = self.jobs.get(job_id) or await self.db.get_job(job_id)
        if not job:
            return None
        if user_id is not None and job.user_id != user_id:
            return None
        if expire and time.time() - job.created_at > self.settings.job_ttl_seconds:
            return None
        self.jobs[job.id] = job
        return job

    async def _save(self, job: Job) -> None:
        self.jobs[job.id] = job
        await self.db.save_job(job)

    async def _finish_error(self, job: Job, message: str) -> None:
        job.status = "error"
        job.error = message[:500]
        await self._save(job)
        self._unregister(job)
        await self.db.log_error(job.user_id, message[:500])
        try:
            await self._edit_job(job, error_screen(job, message))
        except TelegramError:
            log.warning("could not edit error screen")

    async def _finish_cancelled(self, job: Job) -> None:
        job.status = "cancelled"
        await self._save(job)
        self._unregister(job)
        try:
            await self._edit_job(job, status_screen(job))
        except TelegramError:
            log.warning("could not edit cancelled screen")

    async def _request_cancel(self, job: Job) -> None:
        job.cancel_requested = True
        job.cancel_event.set()
        await self._save(job)
        if job.remote and job.status in {"downloading", "uploading"}:
            # Altare checks this persisted flag while downloading.  An upload
            # already started cannot be undone, so completion remains authoritative.
            try:
                await self._edit_job(job, prompt_screen(
                    "🚫 درخواست لغو",
                    "Altare درخواست لغو را دریافت می‌کند؛ اگر آپلود تلگرام شروع شده باشد، ارسال قابل لغو نیست.",
                ))
            except TelegramError:
                pass
        elif job.status in {"probing", "waiting_quality", "queued"}:
            await self._finish_cancelled(job)
        else:
            try:
                await self._edit_job(job, prompt_screen("🚫 در حال لغو", "دانلود و پردازش متوقف می‌شود."))
            except TelegramError:
                pass

    # ------------------------------------------------------------------
    # Job creation and workers
    # ------------------------------------------------------------------
    async def create_job(self, chat_id: int, user_id: int, raw_url: str, reply_to: int | None = None, *, apply_cooldown: bool = True) -> Job | None:
        raw_url = raw_url.strip().strip("<>\"'.,!?")
        try:
            url_syntax(raw_url, allow_adult=self.settings.enable_adult_sources)
        except ValueError as exc:
            await self._send(chat_id, error_screen(None, str(exc)))
            return None
        active_count = sum(
            1 for job_id in self.user_jobs.get(user_id, set())
            if (job := self.jobs.get(job_id)) and job.status in _ACTIVE
        )
        if active_count >= self.settings.max_downloads_per_user:
            await self._send(chat_id, error_screen(None, "یک دانلود فعال دارید؛ ابتدا آن را تمام یا لغو کنید."))
            return None
        if self.probe_queue.full() or self.download_queue.full():
            await self._send(chat_id, error_screen(None, "صف سرور پر است؛ کمی بعد دوباره تلاش کنید."))
            return None
        now = time.monotonic()
        if apply_cooldown and now - self.last_request.get(user_id, 0) < self.settings.request_cooldown_sec:
            await self._send(chat_id, error_screen(None, "لطفاً چند ثانیه صبر کنید و دوباره تلاش کنید."))
            return None
        if apply_cooldown:
            self.last_request[user_id] = now
        user_settings = await self.db.get_settings(user_id)
        job = Job(
            id=secrets.token_urlsafe(9), user_id=user_id, chat_id=chat_id, url=raw_url,
            reply_to_message_id=reply_to, status="probing", preferred_quality=user_settings.default_quality,
        )
        self._register(job)
        await self.db.create_job(job)
        try:
            job.message_id = await self._send(chat_id, status_screen(job))
            await self._save(job)
            self.probe_queue.put_nowait(job.id)
            return job
        except Exception:
            self._unregister(job)
            await self.db.delete_job(job.id)
            self.jobs.pop(job.id, None)
            raise

    async def probe_job(self, job_id: str) -> None:
        job = await self._get_job(job_id, expire=False)
        if not job or job.status in _TERMINAL:
            return
        try:
            if self.worker_client is None:
                job.url = await validate_url_async(job.url, allow_adult=self.settings.enable_adult_sources)
            else:
                job.url = url_syntax(job.url, allow_adult=self.settings.enable_adult_sources)
            job.status = "probing"
            await self._save(job)
            await self._edit_job(job, status_screen(job))
            if self.worker_client is None:
                metadata = await scoped_engine(self.downloader, self.settings, job.user_id, job.chat_id).probe_async(job.url)
            else:
                try:
                    reply = await self.worker_client.request("POST", "/api/v1/probe", {
                        "url": job.url, "user_id": job.user_id, "chat_id": job.chat_id,
                    })
                except (httpx.HTTPError, WorkerAPIError) as exc:
                    raise ExtractionError("بررسی لینک در Altare انجام نشد. نسخه و تنظیمات اتصال هر دو سرویس را بررسی کنید.") from exc
                if reply.get("error"):
                    raise ExtractionError(safe_worker_message(reply["error"]))
                metadata = VideoMetadata.from_dict(reply["metadata"])
            if job.cancel_event.is_set() or job.status in _TERMINAL:
                return
            self.metadata_cache[job.id] = metadata
            job.metadata = metadata.public_dict()
            user_settings = await self.db.get_settings(job.user_id)
            if (self.settings.auto_download or user_settings.auto_download) and metadata.formats:
                option = preferred_format(metadata.formats, user_settings.default_quality) or metadata.formats[0]
                job.selected = asdict(option)
                if option.kind == "audio":
                    job.selected.update({"audio_format": user_settings.audio_format, "audio_bitrate": 192})
                await self._save(job)
                await self._enqueue_download(job)
            else:
                job.status = "waiting_quality"
                await self._save(job)
                await self._edit_job(job, quality_screen(job, metadata, allow_adult=self.settings.enable_adult_sources))
        except DownloadCancelled:
            await self._finish_cancelled(job)
        except Exception as exc:
            log.warning("probe job %s failed (%s)", job.id, type(exc).__name__)
            await self._finish_error(job, public_error(exc))

    async def _enqueue_download(self, job: Job) -> None:
        if job.status in {"queued", "downloading", "uploading"}:
            await self._edit_job(job, error_screen(job, "این دانلود قبلاً در صف یا حال اجراست."))
            return
        self._register(job)
        if job.cancel_event.is_set():
            await self._finish_cancelled(job)
            return
        job.status = "queued"
        await self._save(job)
        await self._edit_job(job, status_screen(job, self._metadata(job)))
        try:
            self.download_queue.put_nowait(job.id)
        except asyncio.QueueFull:
            await self._finish_error(job, "صف دانلود پر است؛ کمی بعد تلاش کنید.")

    def _metadata(self, job: Job) -> VideoMetadata | None:
        if job.id in self.metadata_cache:
            return self.metadata_cache[job.id]
        if not job.metadata:
            return None
        try:
            return VideoMetadata.from_dict(job.metadata)
        except (TypeError, ValueError, KeyError):
            return None

    def _cache_key(self, job: Job, metadata: VideoMetadata, user_settings: UserSettings) -> str:
        if not self.settings.enable_cache or not metadata.cacheable or not metadata.video_id:
            return ""
        selected = job.selected or {}
        payload = {
            "bot_id": self.bot_id,
            "extractor": metadata.extractor,
            "video_id": metadata.video_id,
            "quality": selected.get("quality"),
            "format": selected.get("format_id"),
            "audio_format": selected.get("audio_format", "original") if selected.get("kind") == "audio" else "",
            "subtitle_options": user_settings.send_subtitles,
            "clip_range": job.clip_range,
            "delivery_mode": user_settings.delivery_mode if selected.get("kind") != "audio" else "audio",
            "processing_options": {"audio_bitrate": selected.get("audio_bitrate")},
        }
        import hashlib
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    async def download_job(self, job_id: str) -> None:
        job = await self._get_job(job_id, expire=False)
        if not job or job.status in _TERMINAL:
            return
        try:
            metadata = self._metadata(job)
            if not metadata or not job.selected:
                raise ExtractionError("اطلاعات انتخاب کیفیت ناقص است")
            user_settings = await self.db.get_settings(job.user_id)
            key = self._cache_key(job, metadata, user_settings)
            if key:
                lock = self.cache_locks.setdefault(key, asyncio.Lock())
                async with lock:
                    if not await self._cached_delivery(job, metadata, user_settings, key):
                        await self._download_and_deliver(job, metadata, user_settings, key)
            else:
                await self._download_and_deliver(job, metadata, user_settings, "")
        except DownloadCancelled:
            await self._finish_cancelled(job)
        except FileTooLarge:
            await self._finish_error(job, "حجم فایل از حد مجاز تلگرام یا سرور بیشتر است؛ کیفیت پایین‌تر را انتخاب کنید.")
        except TelegramError as exc:
            message = "ارسال فایل به تلگرام ناموفق بود؛ نتیجه درخواست در شبکه نامشخص است" if exc.unknown_outcome else "ارسال فایل به تلگرام ناموفق بود"
            await self._finish_error(job, message)
        except Exception as exc:
            log.warning("download job %s failed (%s)", job.id, type(exc).__name__)
            await self._finish_error(job, public_error(exc))
        finally:
            if job.status in _TERMINAL:
                self._unregister(job)

    async def _cached_delivery(self, job: Job, metadata: VideoMetadata, user_settings: UserSettings, key: str) -> bool:
        cached = await self.db.get_cache(key)
        if not cached:
            return False
        selected = job.selected or {}
        options = json.loads(cached.get("options_json") or "{}")
        file_id = cached["file_id"]
        caption = self._caption(metadata.title, selected.get("label", ""), options.get("size_bytes"), metadata.duration)
        try:
            if cached["file_type"] == "audio":
                response = await self.api.send_audio(
                    job.chat_id, file_id, str(options.get("filename") or "audio.mp3"),
                    caption=caption, duration=options.get("duration"), title=metadata.title, performer=metadata.uploader,
                    reply_to_message_id=job.reply_to_message_id, file_id=True,
                )
            elif cached["file_type"] == "document":
                response = await self.api.send_document(
                    job.chat_id, file_id, str(options.get("filename") or "video"), caption=caption,
                    reply_to_message_id=job.reply_to_message_id, file_id=True,
                )
            else:
                response = await self.api.send_video_file(
                    job.chat_id, file_id, str(options.get("filename") or "video.mp4"), caption=caption,
                    duration=options.get("duration"), width=options.get("width"), height=options.get("height"),
                    reply_to_message_id=job.reply_to_message_id, file_id=True,
                )
        except TelegramError as exc:
            if exc.unknown_outcome or exc.status_code == 429:
                raise
            description = exc.description.lower()
            if any(x in description for x in ("file id", "wrong file", "invalid", "not found")):
                await self.db.delete_cache(key)
                return False
            raise
        result = DownloadResult(
            path=Path("cached"), filename=str(options.get("filename") or "cached"),
            title=metadata.title, extractor=metadata.extractor, duration=options.get("duration"),
            width=options.get("width"), height=options.get("height"), size_bytes=int(options.get("size_bytes") or 0),
            quality=str(selected.get("quality") or "cached"),
        )
        await self._after_delivery(job, metadata, user_settings, result, response, key, cleaned=True)
        return True

    async def _dispatch_remote(self, job: Job, metadata: VideoMetadata, user_settings: UserSettings) -> None:
        if self.worker_client is None:
            raise ExtractionError("Altare worker is not configured")
        job.remote = True
        job.worker_id = self.settings.worker_name
        job.status = "downloading"
        await self._save(job)
        await self._edit_job(job, status_screen(job, metadata))
        # Live metadata is sent only inside the authenticated HTTPS request.
        # It is not written to SQLite; job.public_dict() remains URL-stripped.
        payload = {
            "job": job.public_dict(),
            "metadata": asdict(metadata),
            "settings": user_settings.to_dict(),
        }
        try:
            response = await self.worker_client.request("POST", "/api/v1/download", payload)
        except (httpx.HTTPError, WorkerAPIError) as exc:
            raise ExtractionError("ارتباط با Altare برقرار نشد؛ وضعیت دانلود را بررسی کنید.") from exc
        if not response.get("accepted"):
            raise ExtractionError("Altare job را قبول نکرد؛ لطفاً دوباره تلاش کنید.")

    async def _download_and_deliver(self, job: Job, metadata: VideoMetadata, user_settings: UserSettings, cache_key: str) -> None:
        if self.settings.remote_downloads:
            await self._dispatch_remote(job, metadata, user_settings)
            return
        selected = dict(job.selected or {})
        # Extra audio settings are job metadata, not FormatOption fields.
        option = FormatOption(**{k: v for k, v in selected.items() if k in FormatOption.__dataclass_fields__})
        loop = asyncio.get_running_loop()

        def on_progress(info: dict[str, Any]) -> None:
            if not user_settings.show_progress:
                return
            now = time.monotonic()
            if now - self.progress_last.get(job.id, 0) < 3:
                return
            self.progress_last[job.id] = now
            total = info.get("total_bytes") or info.get("total_bytes_estimate")
            progress = {
                "downloaded": info.get("downloaded_bytes"), "total": total,
                "speed": info.get("speed"), "eta": info.get("eta"),
            }
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._update_progress(job.id, progress)))

        with tempfile.TemporaryDirectory(prefix=f"job_{job.id}_", dir=self.settings.temp_directory) as tmp_name:
            tmp = Path(tmp_name)
            job.status = "downloading"
            await self._save(job)
            await self._edit_job(job, status_screen(job, metadata))
            result = await scoped_engine(self.downloader, self.settings, job.user_id, job.chat_id).download_async(
                job.url, tmp, option,
                on_progress=on_progress, cancel_event=job.cancel_event,
                audio_format=str(selected.get("audio_format") or "original"),
                audio_bitrate=int(selected.get("audio_bitrate") or 192),
                clip_range=tuple(job.clip_range) if job.clip_range else None,
            )
            job.status = "uploading"
            await self._save(job)
            await self._edit_job(job, status_screen(job, metadata))
            thumbnail = None
            if metadata.thumbnail_url:
                try:
                    thumbnail = await self.downloader.download_cover(metadata, tmp / "thumbnail")
                except Exception:
                    log.warning("thumbnail download failed; uploading without it")
            response = await self._upload_result(job, metadata, user_settings, result, thumbnail=thumbnail)
            cleaned = clear_dir(tmp)
            await self._after_delivery(job, metadata, user_settings, result, response, cache_key, cleaned=cleaned)

    async def _update_progress(self, job_id: str, progress: dict[str, Any]) -> None:
        job = self.jobs.get(job_id)
        if not job or job.status != "downloading":
            return
        metadata = self._metadata(job)
        try:
            await self._edit_job(job, status_screen(job, metadata, progress))
        except TelegramError:
            # Flood control is handled by getUpdates/send retries; do not spam.
            log.warning("progress edit skipped")

    @staticmethod
    def _caption(title: str, quality: str, size: int | None, duration: int | None) -> str:
        lines = [f"🎬 {title}"]
        if quality:
            lines.append(f"🎥 {quality}")
        if size is not None:
            lines.append(f"📦 {size_text(size)}")
        if duration:
            minutes, seconds = divmod(int(duration), 60)
            lines.append(f"⏱ {minutes}:{seconds:02d}")
        return "\n".join(lines)[:1024]

    async def _upload_result(
        self, job: Job, metadata: VideoMetadata, user_settings: UserSettings, result: DownloadResult,
        thumbnail: Path | None = None,
    ) -> dict[str, Any]:
        selected = job.selected or {}
        caption = self._caption(result.title, selected.get("label", ""), result.size_bytes, result.duration)
        if selected.get("kind") == "audio":
            return await self.api.send_audio(
                job.chat_id, result.path, result.filename, caption=caption, duration=result.duration,
                title=result.title, performer=metadata.uploader, reply_to_message_id=job.reply_to_message_id,
            )
        if user_settings.delivery_mode == "document":
            return await self.api.send_document(
                job.chat_id, result.path, result.filename, caption=caption, reply_to_message_id=job.reply_to_message_id,
            )
        return await self.api.send_video_file(
            job.chat_id, result.path, result.filename, caption=caption, duration=result.duration,
            width=result.width, height=result.height, reply_to_message_id=job.reply_to_message_id,
            thumbnail=thumbnail,
        )

    async def _after_delivery(
        self, job: Job, metadata: VideoMetadata, user_settings: UserSettings,
        result: DownloadResult, response: dict[str, Any], cache_key: str, *, cleaned: bool,
    ) -> None:
        file_id = ""
        file_type = "video"
        for kind in ("video", "document", "audio", "photo"):
            value = response.get(kind) if isinstance(response, dict) else None
            if isinstance(value, dict) and value.get("file_id"):
                file_id = str(value["file_id"])
                file_type = kind
                break
        if user_settings.save_history:
            await self.db.add_history(
                job.user_id, title=result.title, url=job.url if metadata.cacheable else None,
                extractor=result.extractor, quality=result.quality, file_size=result.size_bytes, file_id=file_id,
            )
        await self.db.record_usage(job.user_id, result.size_bytes)
        if cache_key and file_id and metadata.cacheable:
            await self.db.set_cache(cache_key, {
                "bot_id": self.bot_id, "extractor": metadata.extractor, "video_id": metadata.video_id,
                "file_id": file_id, "file_type": file_type,
                "options": {
                    "size_bytes": result.size_bytes, "filename": result.filename, "duration": result.duration,
                    "width": result.width, "height": result.height,
                },
            })
        job.status = "done"
        await self._save(job)
        self._unregister(job)
        if user_settings.send_cover and metadata.thumbnail_url and file_type != "photo":
            # Cover is a real optional action; failures do not invalidate the
            # already delivered video.
            try:
                with tempfile.TemporaryDirectory(prefix="cover_", dir=self.settings.temp_directory) as cover_tmp:
                    cover = await self.downloader.download_cover(metadata, Path(cover_tmp))
                    await self.api.send_photo(job.chat_id, cover, caption=result.title[:1024])
            except Exception:
                log.warning("optional cover delivery failed")
        await self._edit_job(job, result_screen(job, result, metadata, cleaned))

    # ------------------------------------------------------------------
    # Authenticated Altare worker API
    # ------------------------------------------------------------------
    async def _worker_job(self, payload: dict[str, Any]) -> Job:
        job_id = str(payload.get("job_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
            raise WorkerAPIError(400, "invalid job id")
        job = self.jobs.get(job_id) or await self.db.get_job(job_id)
        if not job or not job.remote:
            raise WorkerAPIError(404, "remote job not found")
        self.jobs[job.id] = job
        return job

    async def _worker_complete(self, payload: dict[str, Any]) -> dict[str, Any]:
        job = await self._worker_job(payload)
        lock = self.remote_locks.setdefault(job.id, asyncio.Lock())
        async with lock:
            job = self.jobs.get(job.id) or await self.db.get_job(job.id) or job
            self.jobs[job.id] = job
            if job.status in _TERMINAL:
                return {"ok": True, "duplicate": True}
            if job.status not in {"downloading", "uploading"}:
                raise WorkerAPIError(409, "job is not awaiting worker completion")
            worker_id = str(payload.get("worker_id") or "")
            if worker_id and job.worker_id and worker_id != job.worker_id:
                raise WorkerAPIError(409, "worker identity mismatch")
            data = payload.get("result")
            if not isinstance(data, dict):
                raise WorkerAPIError(400, "missing download result")

            def integer(key: str) -> int | None:
                value = data.get(key)
                return int(value) if value is not None else None

            try:
                result = DownloadResult(
                    path=Path("remote"),
                    filename=str(data.get("filename") or "video"),
                    title=str(data.get("title") or "video")[:300],
                    extractor=str(data.get("extractor") or "generic")[:100],
                    duration=integer("duration"),
                    width=integer("width"),
                    height=integer("height"),
                    size_bytes=max(0, int(data.get("size_bytes") or 0)),
                    quality=str(data.get("quality") or "unknown")[:50],
                )
            except (TypeError, ValueError) as exc:
                raise WorkerAPIError(400, "invalid download result") from exc
            metadata = self._metadata(job)
            if metadata is None:
                metadata = VideoMetadata(
                    url="", video_id="", title=result.title, extractor=result.extractor,
                )
            user_settings = await self.db.get_settings(job.user_id)
            raw_response = payload.get("response")
            response: dict[str, Any] = {}
            if isinstance(raw_response, dict):
                for kind in ("video", "document", "audio", "photo"):
                    value = raw_response.get(kind)
                    if isinstance(value, dict) and value.get("file_id"):
                        response[kind] = {"file_id": str(value["file_id"])}
            cache_key = self._cache_key(job, metadata, user_settings)
            await self._after_delivery(
                job, metadata, user_settings, result, response, cache_key,
                cleaned=bool(payload.get("cleaned")),
            )
            return {"ok": True}

    async def _worker_error(self, payload: dict[str, Any]) -> dict[str, Any]:
        job = await self._worker_job(payload)
        if job.status in _TERMINAL:
            return {"ok": True, "duplicate": True}
        message = safe_worker_message(payload.get("message") or "دانلود در Altare ناموفق بود")
        await self._finish_error(job, message)
        return {"ok": True}

    async def _worker_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        job = await self._worker_job(payload)
        if job.status in _TERMINAL:
            return {"ok": True, "duplicate": True}
        status = payload.get("status")
        if status not in {"downloading", "uploading"}:
            raise WorkerAPIError(400, "invalid worker status")
        job.status = status
        await self._save(job)
        progress = payload.get("progress")
        if status == "downloading" and isinstance(progress, dict):
            self.jobs[job.id] = job
            await self._update_progress(job.id, progress)
        else:
            await self._edit_job(job, status_screen(job, self._metadata(job)))
        return {"ok": True}

    async def handle_worker_api(
        self, path: str, payload: dict[str, Any], headers: Any,
    ) -> dict[str, Any]:
        if not worker_authorized(headers, self.settings.worker_api_token):
            raise WorkerAPIError(401, "unauthorized")
        if path == "/api/v1/worker/complete":
            return await self._worker_complete(payload)
        if path == "/api/v1/worker/error":
            return await self._worker_error(payload)
        if path == "/api/v1/worker/cancelled":
            job = await self._worker_job(payload)
            if job.status not in _TERMINAL:
                await self._finish_cancelled(job)
            return {"ok": True}
        if path == "/api/v1/worker/status":
            return await self._worker_status(payload)
        if path.startswith("/api/v1/worker/job/"):
            job_id = path.removeprefix("/api/v1/worker/job/")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
                raise WorkerAPIError(400, "invalid job id")
            job = await self.db.get_job(job_id)
            if not job or not job.remote:
                raise WorkerAPIError(404, "remote job not found")
            return {
                "status": job.status,
                "cancel_requested": job.cancel_requested,
                "remote": job.remote,
                "worker_id": job.worker_id,
            }
        raise WorkerAPIError(404, "not found")

    # ------------------------------------------------------------------
    # Worker loops and recovery
    # ------------------------------------------------------------------
    async def _probe_loop(self) -> None:
        while not self.stopping.is_set():
            job_id = await self.probe_queue.get()
            try:
                await self.probe_job(job_id)
            except Exception:
                log.exception("probe worker error")
            finally:
                self.probe_queue.task_done()

    async def _download_loop(self) -> None:
        while not self.stopping.is_set():
            job_id = await self.download_queue.get()
            try:
                await self.download_job(job_id)
            except Exception:
                log.exception("download worker error")
            finally:
                self.download_queue.task_done()

    async def purge_expired_jobs(self) -> None:
        for job in await self.db.list_jobs():
            if job.status in _TERMINAL and time.time() - job.updated_at > self.settings.job_ttl_seconds:
                await self.db.delete_job(job.id)
                self.jobs.pop(job.id, None)
                self.metadata_cache.pop(job.id, None)

    async def recover_jobs(self) -> None:
        await self.purge_expired_jobs()
        jobs = await self.db.list_jobs({"probing", "waiting_quality", "queued", "downloading", "uploading"})
        for job in jobs:
            job.cancel_event = asyncio.Event()
            if job.remote and job.status in {"downloading", "uploading"}:
                # The worker may have uploaded just before the main process
                # restarted.  Never blindly download/send it a second time.
                job.status = "error"
                job.error = "سرویس اصلی restart شد؛ نتیجه worker نامشخص است. برای جلوگیری از ارسال تکراری، دوباره تلاش کنید."
                await self._save(job)
                self._unregister(job)
                continue
            if job.status in {"probing", "waiting_quality"} or (job.status == "queued" and not job.selected):
                self._register(job)
                job.status = "probing"
                await self._save(job)
                self.probe_queue.put_nowait(job.id)
            elif job.status in {"queued", "downloading"} and job.selected:
                # No upload has started in these states. yt-dlp will resolve a
                # fresh format URL from the format id during the new attempt.
                self._register(job)
                job.status = "queued"
                await self._save(job)
                self.download_queue.put_nowait(job.id)
            else:
                # A restart during upload has an unknown delivery outcome.
                # Never blindly download and send a duplicate.
                job.status = "error"
                job.error = "سرویس restart شد؛ برای جلوگیری از ارسال تکراری، دوباره تلاش کنید."
                await self._save(job)
                self._unregister(job)

    # ------------------------------------------------------------------
    # Message and callback handling
    # ------------------------------------------------------------------
    async def handle_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        user = message.get("from") or {}
        chat_id = chat.get("id")
        user_id = user.get("id")
        if not chat_id or not user_id or chat.get("type") not in {"private", "group", "supergroup"}:
            return
        user_id = int(user_id)
        chat_id = int(chat_id)
        if not await self.can_use(user_id):
            await self._send(chat_id, error_screen(None, "دسترسی به این ربات محدود است."))
            return
        await self._ensure_user(user)
        text = (message.get("text") or "").strip()
        if text.startswith("/"):
            self.pending_clip.pop(user_id, None)
        elif await self._handle_clip_message(user_id, chat_id, text):
            return
        command = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        try:
            if command == "/start":
                await self._send(chat_id, home_screen(self.settings, is_admin=self.is_admin(user_id)))
            elif command == "/help":
                await self._send(chat_id, help_screen())
            elif command == "/quality":
                parts = text.split()
                if len(parts) > 1 and parts[1] in {"best", "720", "480", "360", "audio"}:
                    await self.db.update_settings(user_id, default_quality=parts[1])
                    await self._send(chat_id, settings_screen(await self.db.get_settings(user_id)))
                else:
                    await self._send(chat_id, settings_screen(await self.db.get_settings(user_id)))
            elif command == "/cancel":
                await self._cancel_user(user_id, chat_id)
            elif command == "/status":
                await self._send_status(user_id, chat_id)
            elif command == "/profile":
                await self._send(chat_id, profile_screen(await self.db.get_user(user_id) or {}, await self.db.get_settings(user_id)))
            elif command == "/settings":
                await self._send(chat_id, settings_screen(await self.db.get_settings(user_id)))
            elif command == "/history":
                await self._send(chat_id, history_screen(await self.db.list_history(user_id)))
            elif command == "/sites":
                sites = await asyncio.to_thread(self.downloader.sites)
                await self._send(chat_id, sites_screen(sites, len(sites)))
            elif command == "/admin":
                if not self.is_admin(user_id):
                    await self._send(chat_id, error_screen(None, "این دستور فقط برای مدیران است."))
                else:
                    await self._send(chat_id, admin_screen(await self._admin_stats(), maintenance=self.maintenance))
            elif command:
                await self._send(chat_id, error_screen(None, "دستور ناشناخته است؛ از /help استفاده کنید."))
            else:
                urls = re.findall(r"https?://[^\s<>]+", text)
                if urls:
                    if len(urls) > self.settings.max_downloads_per_user:
                        await self._send(chat_id, error_screen(None, f"حداکثر {self.settings.max_downloads_per_user} لینک در هر پیام مجاز است؛ فقط همین تعداد پردازش می‌شود."))
                    for index, url in enumerate(urls[: self.settings.max_downloads_per_user]):
                        await self.create_job(chat_id, user_id, url, message.get("message_id"), apply_cooldown=index == 0)
                else:
                    await self._send(chat_id, prompt_screen("📥 دانلود جدید", "لینک عمومی ویدیو را در همین چت بفرستید. لینک مستقیماً بررسی می‌شود."))
        except TelegramError:
            log.warning("message handling Telegram error")

    async def _cancel_user(self, user_id: int, chat_id: int) -> None:
        jobs = [self.jobs[x] for x in list(self.user_jobs.get(user_id, set())) if x in self.jobs]
        if not jobs:
            await self._send(chat_id, prompt_screen("ℹ️ لغو دانلود", "دانلود فعالی برای شما وجود ندارد."))
            return
        for job in jobs:
            await self._request_cancel(job)

    async def _send_status(self, user_id: int, chat_id: int) -> None:
        jobs = [self.jobs[x] for x in self.user_jobs.get(user_id, set()) if x in self.jobs]
        if not jobs:
            await self._send(chat_id, prompt_screen("📊 وضعیت ربات", "دانلود فعالی ندارید. کیفیت پیش‌فرض و محدودیت‌ها در تنظیمات قابل مشاهده است."))
            return
        job = jobs[0]
        await self._send(chat_id, status_screen(job, self._metadata(job)))

    async def handle_callback(self, callback: dict[str, Any]) -> None:
        callback_id = str(callback.get("id") or "")
        user = callback.get("from") or {}
        user_id = user.get("id")
        if not callback_id or not user_id:
            return
        user_id = int(user_id)
        await self._answer(callback_id)
        if not await self.can_use(user_id):
            return
        await self._ensure_user(user)
        data = str(callback.get("data") or "")
        try:
            if data.startswith("nav:"):
                await self._handle_nav(user_id, callback, data)
            elif data.startswith("admin:"):
                await self._handle_admin(user_id, callback, data)
            elif data.startswith(("setq:", "toggle:", "history:", "account:")):
                await self._handle_preferences(user_id, callback, data)
            else:
                await self._handle_job_callback(user_id, callback, data)
        except TelegramError:
            log.warning("callback Telegram error")
        except Exception:
            log.exception("callback handler error")

    async def _handle_nav(self, user_id: int, callback: dict[str, Any], data: str) -> None:
        action = data.split(":", 1)[1]
        if action == "new":
            screen = prompt_screen("📥 دانلود جدید", "لینک عمومی ویدیو را در همین چت بفرستید. برای دانلود نیازی به این دکمه نیست.")
        elif action == "home":
            screen = home_screen(self.settings, is_admin=self.is_admin(user_id))
        elif action == "help":
            screen = help_screen()
        elif action == "profile":
            screen = profile_screen(await self.db.get_user(user_id) or {}, await self.db.get_settings(user_id))
        elif action == "history":
            screen = history_screen(await self.db.list_history(user_id))
        elif action == "settings":
            screen = settings_screen(await self.db.get_settings(user_id))
        elif action == "sites":
            sites = await asyncio.to_thread(self.downloader.sites)
            screen = sites_screen(sites, len(sites))
        else:
            return
        await self._edit_callback(callback, screen)

    async def _handle_preferences(self, user_id: int, callback: dict[str, Any], data: str) -> None:
        parts = data.split(":")
        action = parts[0]
        if action == "setq" and len(parts) == 2 and parts[1] in {"best", "720", "480", "360", "audio"}:
            await self.db.update_settings(user_id, default_quality=parts[1])
        elif action == "toggle" and len(parts) == 2:
            current = await self.db.get_settings(user_id)
            mapping = {
                "auto": ("auto_download", not current.auto_download),
                "delivery": ("delivery_mode", "document" if current.delivery_mode == "video" else "video"),
                "progress": ("show_progress", not current.show_progress),
                "cover": ("send_cover", not current.send_cover),
                "history": ("save_history", not current.save_history),
            }
            if parts[1] in mapping:
                key, value = mapping[parts[1]]
                await self.db.update_settings(user_id, **{key: value})
        elif action == "history" and len(parts) == 2 and parts[1] == "clear":
            await self._edit_callback(callback, confirm_screen("🗑 پاک کردن تاریخچه", "همه رکوردهای دانلود این حساب حذف می‌شوند.", "history:confirm_clear", "✅ تایید حذف"))
            return
        elif action == "history" and len(parts) == 2 and parts[1] == "confirm_clear":
            await self.db.clear_history(user_id)
            await self._edit_callback(callback, history_screen([]))
            return
        elif action == "history" and len(parts) == 3 and parts[1] == "again":
            items = await self.db.list_history(user_id, 100)
            item = next((x for x in items if int(x["id"]) == int(parts[2])), None)
            if item and item.get("url"):
                message = callback.get("message") or {}
                chat_id = (message.get("chat") or {}).get("id")
                if chat_id:
                    await self.create_job(int(chat_id), user_id, item["url"], apply_cooldown=False)
            else:
                await self._edit_callback(callback, prompt_screen("↻ دانلود مجدد", "لینک این رکورد ذخیره نشده است؛ یک لینک جدید بفرستید."))
            return
        elif action == "account" and len(parts) == 2 and parts[1] == "delete":
            await self._edit_callback(callback, confirm_screen("❌ حذف حساب", "تاریخچه، تنظیمات و اطلاعات حساب شما حذف می‌شوند.", "account:confirm_delete", "✅ تایید حذف حساب"))
            return
        elif action == "account" and len(parts) == 2 and parts[1] == "confirm_delete":
            if self.user_jobs.get(user_id):
                await self._edit_callback(callback, error_screen(None, "ابتدا دانلودهای فعال را لغو کنید سپس حساب را حذف کنید."))
                return
            await self.db.delete_user(user_id)
            await self._edit_callback(callback, prompt_screen("✅ حساب حذف شد", "اطلاعات حساب و تاریخچه شما از دیتابیس حذف شد."))
            return
        await self._edit_callback(callback, settings_screen(await self.db.get_settings(user_id)))

    async def _handle_job_callback(self, user_id: int, callback: dict[str, Any], data: str) -> None:
        parts = data.split(":")
        action = parts[0]
        if action in {"clip"} and len(parts) > 1 and parts[1] in {"confirm", "edit", "cancel"}:
            await self._handle_clip_callback(user_id, callback, parts)
            return
        if len(parts) < 2:
            return
        job = await self._get_job(parts[1], user_id)
        if not job:
            await self._edit_callback(callback, error_screen(None, "این دکمه منقضی شده یا متعلق به شما نیست."))
            return
        callback_chat = ((callback.get("message") or {}).get("chat") or {}).get("id")
        if callback_chat is not None and int(callback_chat) != job.chat_id:
            await self._edit_callback(callback, error_screen(None, "این دکمه متعلق به چت دیگری است."))
            return
        metadata = self._metadata(job)
        if action == "fmt" and len(parts) == 3 and metadata and job.status == "waiting_quality":
            index = int(parts[2])
            if not 0 <= index < len(metadata.formats):
                return
            option = metadata.formats[index]
            if option.kind != "video":
                return
            if (not self.settings.remote_downloads and not option.size_is_approx and
                    option.size_bytes is not None and option.size_bytes > self.settings.upload_limit_mb * 1024 * 1024):
                await self._edit_callback(callback, error_screen(job, "این فرمت از حد مجاز بزرگ‌تر است؛ فرمت دیگری انتخاب کنید."))
                return
            job.selected = asdict(option)
            await self._save(job)
            await self._enqueue_download(job)
        elif action == "fmtpage" and len(parts) == 3 and metadata and job.status == "waiting_quality":
            job.page = max(0, int(parts[2]))
            await self._save(job)
            await self._edit_job(job, quality_screen(job, metadata, allow_adult=self.settings.enable_adult_sources))
        elif action == "quality" and metadata:
            if job.status in {"downloading", "uploading", "queued", "probing"}:
                await self._edit_callback(callback, error_screen(job, "ابتدا دانلود جاری را لغو کنید."))
            else:
                job.cancel_event = asyncio.Event()
                job.status = "waiting_quality"
                await self._save(job)
                self._register(job)
                await self._edit_job(job, quality_screen(job, metadata, allow_adult=self.settings.enable_adult_sources))
        elif action == "cancel":
            await self._request_cancel(job)
        elif action == "retry":
            message = callback.get("message") or {}
            chat_id = (message.get("chat") or {}).get("id")
            if chat_id:
                await self.create_job(int(chat_id), user_id, job.url, job.reply_to_message_id, apply_cooldown=False)
        elif action == "playlist" and len(parts) == 3 and metadata:
            index = int(parts[2])
            if not 0 <= index < len(metadata.playlist_entries):
                return
            url = metadata.playlist_entries[index].get("webpage_url") or ""
            message = callback.get("message") or {}
            chat_id = (message.get("chat") or {}).get("id")
            if url and chat_id:
                job.cancel_event.set()
                await self._finish_cancelled(job)
                await self.create_job(int(chat_id), user_id, url, apply_cooldown=False)
        elif action == "audio" and metadata:
            if not any(x.kind == "audio" for x in metadata.formats):
                await self._edit_callback(callback, error_screen(job, "فرمت صوتی جداگانه یا قابل استخراج در این منبع پیدا نشد."))
                return
            await self._edit_callback(callback, audio_screen(job, metadata))
        elif action == "audiofmt" and len(parts) == 3 and metadata:
            index = int(parts[2])
            if not 0 <= index < len(metadata.formats) or metadata.formats[index].kind != "audio":
                return
            option = metadata.formats[index]
            job.audio_option = asdict(option)
            await self._save(job)
            await self._edit_callback(callback, audio_codec_screen(job, option))
        elif action == "audiocodec" and len(parts) == 4 and job.audio_option:
            codec = parts[2]
            try:
                bitrate = int(parts[3])
            except ValueError:
                return
            if codec not in {"original", "mp3", "m4a", "aac", "opus", "wav", "flac"}:
                return
            if codec == "mp3" and bitrate not in {128, 256, 320}:
                return
            if codec != "mp3":
                bitrate = 0
            if codec != "original" and not self.settings.remote_downloads and not self.downloader.ffmpeg:
                await self._edit_callback(callback, error_screen(job, "FFmpeg برای تبدیل صدا نصب نیست؛ کیفیت اصلی را انتخاب کنید."))
                return
            selected = dict(job.audio_option)
            selected.update({"kind": "audio", "audio_format": codec, "audio_bitrate": bitrate})
            job.selected = selected
            await self._save(job)
            await self._enqueue_download(job)
        elif action == "cover" and metadata:
            if not metadata.thumbnail_url:
                await self._edit_callback(callback, error_screen(job, "کاور برای این ویدیو در دسترس نیست."))
                return
            await self._deliver_cover(job, metadata, callback)
        elif action == "subs" and metadata:
            if not metadata.subtitles:
                await self._edit_callback(callback, error_screen(job, "زیرنویسی برای این ویدیو در metadata وجود ندارد."))
                return
            await self._edit_callback(callback, subtitle_screen(job, metadata))
        elif action == "sub" and len(parts) == 3 and metadata:
            await self._deliver_subtitle(job, metadata, int(parts[2]), callback)
        elif action == "clip" and metadata:
            if not metadata.duration:
                await self._edit_callback(callback, error_screen(job, "مدت ویدیو مشخص نیست؛ امکان اعتبارسنجی برش وجود ندارد."))
                return
            self.pending_clip[user_id] = {"job_id": job.id, "stage": "start"}
            await self._edit_callback(callback, clip_time_screen(job, "start"))

    async def _deliver_cover(self, job: Job, metadata: VideoMetadata, callback: dict[str, Any]) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="cover_", dir=self.settings.temp_directory) as tmp:
                cover = await self.downloader.download_cover(metadata, Path(tmp))
                await self.api.send_photo(job.chat_id, cover, caption=metadata.title[:1024])
            await self._edit_callback(callback, prompt_screen("🖼 کاور ارسال شد", "کاور واقعی ویدیو برای شما ارسال شد."))
        except Exception as exc:
            await self._edit_callback(callback, error_screen(job, public_error(exc)))

    async def _deliver_subtitle(self, job: Job, metadata: VideoMetadata, index: int, callback: dict[str, Any]) -> None:
        if not 0 <= index < len(metadata.subtitles):
            return
        subtitle = metadata.subtitles[index]
        fmt = "vtt" if "vtt" in subtitle.formats and "srt" not in subtitle.formats else "srt"
        try:
            with tempfile.TemporaryDirectory(prefix="subtitle_", dir=self.settings.temp_directory) as tmp:
                path = await scoped_engine(self.downloader, self.settings, job.user_id, job.chat_id).download_subtitle(job.url, subtitle.language, Path(tmp), fmt)
                await self.api.send_document(job.chat_id, path, path.name, caption=f"💬 {metadata.title} • {subtitle.language}")
            await self._edit_callback(callback, prompt_screen("✅ زیرنویس ارسال شد", f"زیرنویس {subtitle.language} ({fmt.upper()}) برای شما ارسال شد."))
        except Exception as exc:
            await self._edit_callback(callback, error_screen(job, public_error(exc)))

    async def _handle_clip_callback(self, user_id: int, callback: dict[str, Any], parts: list[str]) -> None:
        action = parts[1]
        job = await self._get_job(parts[2], user_id) if len(parts) > 2 else None
        if not job:
            return
        if action == "cancel":
            self.pending_clip.pop(user_id, None)
            metadata = self._metadata(job)
            if metadata:
                await self._edit_callback(callback, quality_screen(job, metadata, allow_adult=self.settings.enable_adult_sources))
        elif action == "edit":
            self.pending_clip[user_id] = {"job_id": job.id, "stage": "start"}
            await self._edit_callback(callback, clip_time_screen(job, "start"))
        elif action == "confirm" and job.clip_range:
            metadata = self._metadata(job)
            if not metadata:
                return
            if not job.selected:
                option = next((x for x in metadata.formats if x.kind == "video"), None)
                if not option:
                    return
                job.selected = asdict(option)
            self.pending_clip.pop(user_id, None)
            await self._enqueue_download(job)

    async def _handle_clip_message(self, user_id: int, chat_id: int, text: str) -> bool:
        pending = self.pending_clip.get(user_id)
        if not pending or not text:
            return False
        job = await self._get_job(pending["job_id"], user_id)
        if not job:
            self.pending_clip.pop(user_id, None)
            return False
        value = parse_timestamp(text)
        if value is None:
            await self._send(chat_id, prompt_screen("✂️ زمان نامعتبر", "زمان را به شکل 00:01:20، 01:20 یا 80 ثانیه بفرست."))
            return True
        if pending["stage"] == "start":
            pending["start"] = value
            pending["stage"] = "end"
            await self._send(chat_id, clip_time_screen(job, "end", value))
        elif pending["stage"] == "end":
            start = float(pending.get("start") or 0)
            metadata = self._metadata(job)
            if value <= start or value - start > 7200 or (metadata and metadata.duration and value > metadata.duration):
                await self._send(chat_id, prompt_screen("✂️ بازه نامعتبر", "زمان پایان باید بعد از شروع، داخل مدت ویدیو و حداکثر دو ساعت بعد از شروع باشد."))
                return True
            job.clip_range = [start, value]
            await self._save(job)
            pending["stage"] = "confirm"
            await self._send(chat_id, clip_time_screen(job, "confirm"))
        return True

    # ------------------------------------------------------------------
    # Admin callbacks
    # ------------------------------------------------------------------
    async def _admin_stats(self) -> dict[str, Any]:
        import os
        stats = await self.db.stats()
        try:
            usage = shutil.disk_usage(self.settings.temp_directory)
            stats["disk_free_gb"] = usage.free / (1024 ** 3)
        except OSError:
            stats["disk_free_gb"] = None
        try:
            values: dict[str, float] = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, raw = line.split(":", 1)
                values[key] = int(raw.strip().split()[0]) / 1024
            total = values.get("MemTotal", 0)
            available = values.get("MemAvailable", 0)
            stats["ram_total_mb"] = total
            stats["ram_used_mb"] = max(0, total - available)
        except (OSError, ValueError, IndexError):
            stats["ram_total_mb"] = None
            stats["ram_used_mb"] = None
        try:
            stats["cpu_load"] = os.getloadavg()[0]
        except (OSError, AttributeError):
            stats["cpu_load"] = None
        return stats

    async def _handle_admin(self, user_id: int, callback: dict[str, Any], data: str) -> None:
        if not self.is_admin(user_id):
            return
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else "home"
        if action == "home":
            self.maintenance = await self.db.get_setting("maintenance", "false") == "true"
            await self._edit_callback(callback, admin_screen(await self._admin_stats(), maintenance=self.maintenance))
        elif action == "users":
            await self._edit_callback(callback, admin_users_screen(await self.db.list_users()))
        elif action in {"confirm_ban", "confirm_unban"} and len(parts) == 3:
            target = int(parts[2])
            banning = action == "confirm_ban"
            await self._edit_callback(callback, confirm_screen(
                "🚫 مسدودسازی کاربر" if banning else "✅ رفع مسدودی کاربر",
                f"کاربر {target} {'مسدود' if banning else 'از مسدودی خارج'} می‌شود.", f"admin:do_{'ban' if banning else 'unban'}:{target}",
                "✅ تایید", 
            ))
        elif action in {"do_ban", "do_unban"} and len(parts) == 3:
            target = int(parts[2])
            await self.db.set_banned(target, action == "do_ban")
            await self.db.log_admin(user_id, action, str(target))
            await self._edit_callback(callback, admin_users_screen(await self.db.list_users()))
        elif action == "cleanup":
            await self._edit_callback(callback, confirm_screen("🗄 پاک‌سازی موقت", "فایل‌های موقت قدیمی و رها‌شده حذف می‌شوند؛ پوشه دانلودهای فعال دست نمی‌خورد.", "admin:do_cleanup", "✅ تایید پاک‌سازی"))
        elif action == "do_cleanup":
            sweep_stale_temp(self.settings.temp_directory)
            await self.db.log_admin(user_id, "cleanup", "stale-files")
            await self._edit_callback(callback, admin_screen(await self._admin_stats(), maintenance=self.maintenance))
        elif action == "cache":
            await self._edit_callback(callback, confirm_screen("🗄 پاک‌سازی Cache", "همه file_idهای ذخیره‌شده حذف می‌شوند؛ دانلود بعدی از منبع انجام می‌شود.", "admin:do_cache", "✅ تایید پاک‌سازی Cache"))
        elif action == "do_cache":
            await self.db.clear_cache()
            await self.db.log_admin(user_id, "clear_cache", "")
            await self._edit_callback(callback, admin_screen(await self._admin_stats(), maintenance=self.maintenance))
        elif action == "version":
            version = await asyncio.to_thread(self.downloader.version)
            await self._edit_callback(callback, prompt_screen("🔧 yt-dlp", f"نسخه نصب‌شده: {version}"))
        elif action == "errors":
            await self._edit_callback(callback, admin_errors_screen(await self.db.list_errors()))
        elif action == "maintenance":
            await self._edit_callback(callback, confirm_screen("🔧 حالت تعمیرات", "کاربران غیرمدیر نمی‌توانند از ربات استفاده کنند.", "admin:do_maintenance", "✅ تایید تغییر حالت"))
        elif action == "do_maintenance":
            self.maintenance = not self.maintenance
            await self.db.set_setting("maintenance", str(self.maintenance).lower())
            await self.db.log_admin(user_id, "maintenance", str(self.maintenance))
            await self._edit_callback(callback, admin_screen(await self._admin_stats(), maintenance=self.maintenance))

    # ------------------------------------------------------------------
    # Polling, health check, shutdown
    # ------------------------------------------------------------------
    async def poll(self) -> None:
        while not self.stopping.is_set():
            try:
                if time.monotonic() - self.last_purge > 300:
                    await self.purge_expired_jobs()
                    self.last_purge = time.monotonic()
                updates = await self.api.get_updates(self.offset, self.settings.poll_timeout)
                for update in updates:
                    self.offset = int(update["update_id"]) + 1
                    if "message" in update:
                        await self.handle_message(update["message"])
                    elif "callback_query" in update:
                        await self.handle_callback(update["callback_query"])
            except TelegramError as exc:
                if exc.retry_after:
                    await asyncio.sleep(min(exc.retry_after, 30))
                else:
                    log.warning("getUpdates failed (%s)", exc.method)
                    await asyncio.sleep(3)

    def start_health_server(self) -> None:
        self.loop = asyncio.get_running_loop()
        bot = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _api(self, payload: dict[str, Any]) -> dict[str, Any]:
                if bot.loop is None:
                    raise RuntimeError("event loop is not running")
                future = asyncio.run_coroutine_threadsafe(
                    bot.handle_worker_api(self.path, payload, self.headers), bot.loop,
                )
                return future.result(timeout=30)

            def do_GET(self) -> None:
                if self.path.startswith("/api/v1/worker/"):
                    try:
                        result = self._api({})
                    except WorkerAPIError as exc:
                        self._json(exc.status_code, {"error": safe_worker_message(exc.message)})
                    except Exception:
                        self._json(503, {"error": "worker API unavailable"})
                    else:
                        self._json(200, result)
                    return
                # Keep the original health endpoint compatible with UpPCoder.
                self._json(200, {"status": "ok", "app": "SilentDL"})

            def do_POST(self) -> None:
                if not self.path.startswith("/api/v1/worker/"):
                    self._json(404, {"error": "not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > 4 * 1024 * 1024:
                        raise ValueError("invalid request size")
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError("invalid JSON")
                except (ValueError, TypeError, json.JSONDecodeError):
                    self._json(400, {"error": "invalid request"})
                    return
                try:
                    result = self._api(payload)
                except WorkerAPIError as exc:
                    self._json(exc.status_code, {"error": safe_worker_message(exc.message)})
                except Exception:
                    self._json(503, {"error": "worker API unavailable"})
                else:
                    self._json(200, result)

            def log_message(self, *_args: Any) -> None:
                return

        self.health_server = ThreadingHTTPServer(("0.0.0.0", self.settings.port), Handler)
        import threading
        threading.Thread(target=self.health_server.serve_forever, daemon=True).start()
        log.info("health/worker API listening on 0.0.0.0:%s", self.settings.port)

    async def run(self) -> None:
        self.settings.validate()
        await self.db.init()
        sweep_stale_temp(self.settings.temp_directory)
        me = await self.api.get_me()
        self.bot_id = str(me["id"])
        log.info("SilentDL connected as @%s", me.get("username") or "unknown")
        try:
            await self.api.delete_webhook()
            await self.api.set_my_commands([
                {"command": "start", "description": "صفحه اصلی"},
                {"command": "help", "description": "راهنما"},
                {"command": "quality", "description": "تنظیم کیفیت"},
                {"command": "status", "description": "وضعیت دانلود"},
                {"command": "cancel", "description": "لغو دانلود"},
            ])
        except TelegramError:
            log.warning("webhook/commands setup failed")
        self.maintenance = await self.db.get_setting("maintenance", "false") == "true"
        await self.recover_jobs()
        self.start_health_server()
        self.workers = [
            asyncio.create_task(self._probe_loop(), name="silentdl-probe"),
            *[asyncio.create_task(self._download_loop(), name=f"silentdl-download-{i}") for i in range(self.settings.max_concurrent_downloads)],
        ]
        try:
            await self.poll()
        finally:
            await self.stop()

    async def stop(self) -> None:
        self.stopping.set()
        for task in self.workers:
            task.cancel()
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
        for job in list(self.jobs.values()):
            job.cancel_event.set()
        if self.health_server:
            self.health_server.shutdown()
            self.health_server.server_close()
            self.health_server = None
        if self.worker_client:
            await self.worker_client.close()
            self.worker_client = None
        self.loop = None
        await self.api.close()


async def main(settings: Settings | None = None) -> None:
    try:
        settings = settings or Settings.from_env()
    except ValueError as exc:
        logging.basicConfig(level=logging.INFO)
        logging.critical("configuration error: %s", exc)
        raise SystemExit(1) from exc
    configure_logging(
        getattr(logging, settings.log_level, logging.INFO),
        secrets=(settings.bot_token, settings.worker_api_token),
    )
    bot = SilentDLBot(settings)
    try:
        await bot.run()
    except KeyboardInterrupt:
        pass
    except (ValueError, TelegramError) as exc:
        log.critical("startup failed: %s", sanitize_log_value(exc))
    finally:
        if not bot.stopping.is_set():
            await bot.stop()


if __name__ == "__main__":
    asyncio.run(main())
