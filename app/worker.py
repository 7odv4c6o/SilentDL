"""Altare download worker.

Run with ``BOT_MODE=worker``.  This process never polls Telegram updates.  The
main UpPCoder process pushes a job over authenticated HTTP; this worker downloads
and uploads the file itself, then reports the Telegram file_id to UpPCoder.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
from dataclasses import asdict
import json
import logging
import re
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from .config import Settings
from .downloader import scoped_engine, DownloadCancelled, Downloader, FileTooLarge
from .logging_utils import configure_logging
from .models import DownloadResult, FormatOption, Job, UserSettings, VideoMetadata
from .security import public_error, sanitize_log_value, url_syntax, validate_url_async
from .telegram import TelegramClient, TelegramError
from .worker_common import (
    WorkerAPIError,
    WorkerHttpClient,
    safe_worker_message,
    worker_authorized,
)

log = logging.getLogger("silentdl.worker")


def clear_directory(directory: Path) -> bool:
    try:
        for child in directory.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        return not any(directory.iterdir())
    except OSError:
        return False


def delivery_response(response: dict[str, Any]) -> dict[str, Any]:
    """Keep only Telegram file identifiers, not a raw server response."""
    result: dict[str, Any] = {}
    for kind in ("video", "document", "audio", "photo"):
        value = response.get(kind) if isinstance(response, dict) else None
        if isinstance(value, dict) and value.get("file_id"):
            result[kind] = {"file_id": str(value["file_id"])}
    return result


class AltareWorker:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.telegram = TelegramClient(
            settings.bot_token,
            api_base=settings.api_base,
            enable_rich=False,
        )
        self.downloader = Downloader(
            max_file_size_mb=settings.upload_limit_mb,
            cookies_file=settings.cookies_file,
            allow_adult=settings.enable_adult_sources,
            download_timeout=settings.download_timeout,
        )
        self.downloader.recheck_dns = True
        self.main_client = WorkerHttpClient(settings.main_api_url, settings.worker_api_token)
        self.settings.temp_directory.mkdir(parents=True, exist_ok=True)
        self.semaphore = asyncio.Semaphore(max(1, settings.max_concurrent_downloads))
        self.active: set[str] = set()
        self.tasks: set[asyncio.Task[Any]] = set()
        self.stopping = asyncio.Event()
        self.server: ThreadingHTTPServer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    def authorized(self, headers: Any) -> bool:
        return worker_authorized(headers, self.settings.worker_api_token)

    def _parse_payload(self, payload: dict[str, Any]) -> tuple[Job, VideoMetadata, UserSettings]:
        if not isinstance(payload, dict):
            raise WorkerAPIError(400, "invalid worker payload")
        try:
            job = Job.from_dict(payload["job"])
            metadata = VideoMetadata.from_dict(payload["metadata"])
            settings = UserSettings.from_row(payload["settings"], int(job.user_id))
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise WorkerAPIError(400, "invalid worker payload") from exc
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job.id or ""):
            raise WorkerAPIError(400, "invalid job id")
        if not isinstance(job.user_id, int) or not isinstance(job.chat_id, int):
            raise WorkerAPIError(400, "invalid job ownership")
        if not job.url or not isinstance(job.selected, dict) or not job.selected:
            raise WorkerAPIError(400, "job has no download selection")
        try:
            job.url = url_syntax(job.url, allow_adult=self.settings.enable_adult_sources)
        except ValueError as exc:
            raise WorkerAPIError(400, "invalid job URL") from exc
        return job, metadata, settings

    async def handle_probe(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.stopping.is_set():
            raise WorkerAPIError(503, "worker is stopping")
        async with self.semaphore:
            try:
                url = await validate_url_async(payload.get("url", ""), allow_adult=self.settings.enable_adult_sources)
                engine = scoped_engine(self.downloader, self.settings, payload.get("user_id"), payload.get("chat_id"))
                metadata = await engine.probe_async(url)
                return {"metadata": asdict(metadata)}
            except Exception as exc:
                log.warning("worker probe failed (%s)", type(exc).__name__)
                return {"error": public_error(exc)}

    async def handle_download(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.stopping.is_set():
            raise WorkerAPIError(503, "worker is stopping")
        job, metadata, user_settings = self._parse_payload(payload)
        if job.id in self.active:
            # The original request is still running.  Do not start a second
            # upload; the original completion callback remains authoritative.
            return {"accepted": True, "duplicate": True, "job_id": job.id}
        self.active.add(job.id)
        try:
            task = asyncio.create_task(self._run_job(job, metadata, user_settings))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        except Exception:
            self.active.discard(job.id)
            raise
        return {"accepted": True, "job_id": job.id}

    async def _run_job(self, job: Job, metadata: VideoMetadata, user_settings: UserSettings) -> None:
        cancel_event = asyncio.Event()
        watcher = asyncio.create_task(self._watch_cancel(job.id, cancel_event))
        try:
            async with self.semaphore:
                await self._process_job(job, metadata, user_settings, cancel_event)
        except asyncio.CancelledError:
            raise
        except DownloadCancelled:
            await self._report("cancelled", {"job_id": job.id})
        except FileTooLarge:
            await self._report_error(job.id, "حجم فایل از حد مجاز تلگرام یا worker بیشتر است.", False)
        except TelegramError as exc:
            message = (
                "ارسال فایل به تلگرام انجام شد اما تأیید شبکه دریافت نشد؛ از ارسال مجدد خودکار خودداری کنید."
                if exc.unknown_outcome else "ارسال فایل به تلگرام در Altare ناموفق بود."
            )
            await self._report_error(job.id, message, exc.unknown_outcome)
        except Exception as exc:
            log.warning("remote download %s failed (%s)", job.id, type(exc).__name__)
            await self._report_error(job.id, public_error(exc), False)
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            self.active.discard(job.id)

    async def _process_job(
        self,
        job: Job,
        metadata: VideoMetadata,
        user_settings: UserSettings,
        cancel_event: asyncio.Event,
    ) -> None:
        selected = dict(job.selected or {})
        option = FormatOption(**{k: v for k, v in selected.items() if k in FormatOption.__dataclass_fields__})
        loop = asyncio.get_running_loop()
        last_progress = 0.0

        def on_progress(info: dict[str, Any]) -> None:
            nonlocal last_progress
            if not user_settings.show_progress:
                return
            now = time.monotonic()
            if now - last_progress < 3:
                return
            last_progress = now
            progress = {
                "downloaded": info.get("downloaded_bytes"),
                "total": info.get("total_bytes") or info.get("total_bytes_estimate"),
                "speed": info.get("speed"),
                "eta": info.get("eta"),
            }
            try:
                loop.call_soon_threadsafe(self._schedule_progress, job.id, progress)
            except RuntimeError:
                pass

        with tempfile.TemporaryDirectory(prefix=f"remote_{job.id}_", dir=self.settings.temp_directory) as tmp_name:
            tmp = Path(tmp_name)
            result = await scoped_engine(self.downloader, self.settings, job.user_id, job.chat_id).download_async(
                job.url,
                tmp,
                option,
                on_progress=on_progress,
                cancel_event=cancel_event,
                audio_format=str(selected.get("audio_format") or "original"),
                audio_bitrate=int(selected.get("audio_bitrate") or 192),
                clip_range=tuple(job.clip_range) if job.clip_range else None,
            )
            if cancel_event.is_set():
                raise DownloadCancelled("دانلود توسط کاربر لغو شد")
            await self._report("status", {"job_id": job.id, "status": "uploading"})
            thumbnail = None
            if metadata.thumbnail_url:
                try:
                    thumbnail = await self.downloader.download_cover(metadata, tmp / "thumbnail")
                except Exception:
                    log.warning("remote thumbnail download failed for %s", job.id)
            response = await self._upload_result(job, metadata, user_settings, result, thumbnail)
            cleaned = clear_directory(tmp)
            await self._report("complete", {
                "job_id": job.id,
                "worker_id": self.settings.worker_name,
                "result": {
                    "filename": result.filename,
                    "title": result.title,
                    "extractor": result.extractor,
                    "duration": result.duration,
                    "width": result.width,
                    "height": result.height,
                    "size_bytes": result.size_bytes,
                    "quality": result.quality,
                },
                "response": delivery_response(response),
                "cleaned": cleaned,
            })

    @staticmethod
    def _caption(title: str, quality: str, size: int | None, duration: int | None) -> str:
        from .screens import size_text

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
        self,
        job: Job,
        metadata: VideoMetadata,
        user_settings: UserSettings,
        result: DownloadResult,
        thumbnail: Path | None,
    ) -> dict[str, Any]:
        selected = job.selected or {}
        caption = self._caption(result.title, selected.get("label", ""), result.size_bytes, result.duration)
        if selected.get("kind") == "audio":
            return await self.telegram.send_audio(
                job.chat_id, result.path, result.filename, caption=caption, duration=result.duration,
                title=result.title, performer=metadata.uploader, reply_to_message_id=job.reply_to_message_id,
            )
        if user_settings.delivery_mode == "document":
            return await self.telegram.send_document(
                job.chat_id, result.path, result.filename, caption=caption,
                reply_to_message_id=job.reply_to_message_id,
            )
        return await self.telegram.send_video_file(
            job.chat_id, result.path, result.filename, caption=caption, duration=result.duration,
            width=result.width, height=result.height, reply_to_message_id=job.reply_to_message_id,
            thumbnail=thumbnail,
        )

    def _schedule_progress(self, job_id: str, progress: dict[str, Any]) -> None:
        if job_id not in self.active or self.stopping.is_set():
            return
        task = asyncio.create_task(self._report("status", {
            "job_id": job_id, "status": "downloading", "progress": progress,
        }))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _watch_cancel(self, job_id: str, cancel_event: asyncio.Event) -> None:
        while not self.stopping.is_set() and not cancel_event.is_set():
            try:
                data = await self.main_client.request("GET", f"/api/v1/worker/job/{job_id}")
                if data.get("cancel_requested") or data.get("status") == "cancelled":
                    cancel_event.set()
                    return
            except WorkerAPIError as exc:
                if exc.status_code == 404:
                    cancel_event.set()
                    return
            except httpx.HTTPError:
                # A temporary main-server outage must not cancel a download.
                pass
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                return

    async def _report(self, action: str, payload: dict[str, Any]) -> bool:
        for attempt in range(3):
            try:
                await self.main_client.request("POST", f"/api/v1/worker/{action}", payload)
                return True
            except WorkerAPIError as exc:
                if exc.status_code in {400, 401, 403, 404, 409}:
                    return False
            except (httpx.HTTPError, RuntimeError):
                # A closed client during shutdown must not create an unhandled
                # background-task exception.  Delivery is never retried here.
                pass
            if attempt < 2:
                await asyncio.sleep(1 << attempt)
        log.warning("could not report %s for %s", action, payload.get("job_id", "unknown"))
        return False

    async def _report_error(self, job_id: str, message: str, unknown_outcome: bool) -> None:
        await self._report("error", {
            "job_id": job_id,
            "message": safe_worker_message(message),
            "unknown_outcome": bool(unknown_outcome),
        })

    def start_server(self) -> None:
        if self.loop is None:
            self.loop = asyncio.get_running_loop()
        service = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._json(200, {"status": "ok", "app": "SilentDL-worker"})
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self) -> None:
                if self.path not in {"/api/v1/download", "/api/v1/probe"}:
                    self._json(404, {"error": "not found"})
                    return
                if not service.authorized(self.headers):
                    self._json(401, {"error": "unauthorized"})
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
                    probe = self.path == "/api/v1/probe"
                    action = service.handle_probe if probe else service.handle_download
                    future = asyncio.run_coroutine_threadsafe(action(payload), service.loop)
                    result = future.result(timeout=110 if probe else 15)
                except WorkerAPIError as exc:
                    self._json(exc.status_code, {"error": safe_worker_message(exc.message)})
                except (concurrent.futures.TimeoutError, RuntimeError):
                    self._json(503, {"error": "worker is unavailable"})
                except Exception:
                    self._json(400, {"error": "invalid worker request"})
                else:
                    self._json(200 if probe else 202, result)

            def log_message(self, *_args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("0.0.0.0", self.settings.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        log.info("Altare worker listening on 0.0.0.0:%s", self.settings.port)

    async def run(self) -> None:
        self.settings.validate()
        self.settings.temp_directory.mkdir(parents=True, exist_ok=True)
        self.loop = asyncio.get_running_loop()
        self.start_server()
        try:
            await self.stopping.wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        self.stopping.set()
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        await self.main_client.close()
        await self.telegram.close()


async def main(settings: Settings | None = None) -> None:
    try:
        settings = settings or Settings.from_env()
        settings.validate()
    except ValueError as exc:
        logging.basicConfig(level=logging.INFO)
        logging.critical("configuration error: %s", exc)
        raise SystemExit(1) from exc
    configure_logging(
        getattr(logging, settings.log_level, logging.INFO),
        secrets=(settings.bot_token, settings.worker_api_token),
    )
    worker = AltareWorker(settings)
    try:
        await worker.run()
    except KeyboardInterrupt:
        pass
    except (ValueError, TelegramError, httpx.HTTPError) as exc:
        log.critical("worker startup failed: %s", sanitize_log_value(exc))
    finally:
        if not worker.stopping.is_set():
            await worker.stop()


if __name__ == "__main__":
    asyncio.run(main())
