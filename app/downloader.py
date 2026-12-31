"""yt-dlp + FFmpeg download engine.

All blocking yt-dlp and FFmpeg work is exposed through ``*_async`` methods and
must be awaited from the bot event loop.  No shell command is constructed from
user input.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import shutil
from urllib.parse import urlsplit, parse_qs
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import yt_dlp
from yt_dlp.utils import DownloadError

from .source import category, explain, supports_page, public_info
from .models import DownloadResult, FormatOption, SubtitleOption, VideoMetadata
from .security import validate_url, SafeMessage, adult_url, download_public_file, public_error, safe_filename

log = logging.getLogger("silentdl.downloader")
ProgressCallback = Callable[[dict[str, Any]], None]


class DownloadCancelled(Exception):
    pass


class FileTooLarge(Exception):
    pass


class ExtractionError(SafeMessage):
    pass


class FFmpegError(Exception):
    pass


def find_ffmpeg() -> str | None:
    executable = shutil.which("ffmpeg")
    if executable:
        return executable
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_ffprobe() -> str | None:
    return shutil.which("ffprobe")


def _number(value: Any) -> int | None:
    try:
        return int(float(value)) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _size(format_info: dict[str, Any]) -> tuple[int | None, bool]:
    exact = _number(format_info.get("filesize"))
    if exact is not None:
        return exact, False
    approximate = _number(format_info.get("filesize_approx"))
    if approximate is not None:
        return approximate, True
    return None, False


def _format_label(item: dict[str, Any], *, audio: bool = False) -> str:
    if audio:
        bitrate = _number(item.get("abr") or item.get("tbr"))
        ext = str(item.get("ext") or "audio").upper()
        return f"🎧 {ext}" + (f" • {bitrate} kbps" if bitrate else "")
    height = _number(item.get("height"))
    width = _number(item.get("width"))
    fps = _number(item.get("fps"))
    ext = str(item.get("ext") or "video").upper()
    if height:
        label = f"{height}p"
        if width and width < height:
            label += " عمودی"
    elif width:
        label = f"{width}px"
    else:
        label = ext
    if fps and fps >= 60:
        label += f" • {fps}FPS"
    note = str(item.get("format_note") or "")
    if "hdr" in note.lower():
        label += " • HDR"
    return f"{label} • {ext}"


class _QuietLogger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def debug(self, message: str) -> None:
        return

    def info(self, message: str) -> None:
        return

    def warning(self, message: str) -> None:
        # Do not persist raw extractor messages: they can contain signed URLs.
        if len(self.warnings) < 10:
            self.warnings.append(str(message)[:200])

    def error(self, message: str) -> None:
        if len(self.warnings) < 10:
            self.warnings.append(str(message)[:200])


class Downloader:
    def __init__(
        self,
        *,
        max_file_size_mb: int = 45,
        cookies_file: str = "",
        allow_adult: bool = False,
        age_limit: int = 18,
        download_timeout: int = 1800,
    ) -> None:
        self.max_bytes = int(max_file_size_mb * 1024 * 1024)
        self.cookies_file = cookies_file
        self.allow_adult = allow_adult
        self.recheck_dns = False
        self.age_limit = age_limit
        self.download_timeout = download_timeout
        self.ffmpeg = find_ffmpeg()
        self.ffprobe = find_ffprobe()

    def _base_opts(self, logger: _QuietLogger) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "noprogress": True,
            "no_warnings": False,
            "logger": logger,
            "socket_timeout": 30,
            "retries": 2,
            "fragment_retries": 2,
            "extractor_retries": 2,
            "retry_sleep_functions": {
                "http": lambda n: min(2 ** n, 8),
                "fragment": lambda n: min(2 ** n, 8),
                "extractor": lambda n: min(2 ** n, 8),
            },
            "concurrent_fragment_downloads": 1,
            "restrictfilenames": True,
            "overwrites": True,
            "noplaylist": True,
            "age_limit": self.age_limit,
        }
        runtime = shutil.which("deno")
        if not runtime:
            try:
                from deno import find_deno_bin
                runtime = find_deno_bin()
            except (ImportError, OSError, RuntimeError):
                runtime = None
        if runtime:
            opts["js_runtimes"] = {"deno": {"path": str(runtime)}}
        if self.ffmpeg:
            opts["ffmpeg_location"] = self.ffmpeg
        if self.cookies_file:
            try:
                # A separate in-memory jar for every job, including read-only mounts.
                raw = Path(self.cookies_file).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError) as exc:
                raise ExtractionError("[SESSION] فایل نشست روی این سرویس قابل خواندن نیست.") from exc
            if not raw.startswith(("# Netscape HTTP Cookie File", "# HTTP Cookie File")):
                raise ExtractionError("[SESSION] قالب فایل نشست معتبر نیست.")
            opts["cookiefile"] = io.StringIO(raw)
        return opts

    def _check_cancel(self, cancel_event: asyncio.Event | None) -> None:
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelled("دانلود توسط کاربر لغو شد")

    def _metadata(self, info: dict[str, Any], url: str) -> VideoMetadata:
        raw_formats = info.get("formats") or []
        if not raw_formats and info.get("url"):
            raw_formats = [info]
        progressive: list[dict[str, Any]] = []
        video_only: list[dict[str, Any]] = []
        audio_only: list[dict[str, Any]] = []
        oversized = False
        for item in raw_formats:
            if isinstance(item, dict) and (item.get("has_drm") is True or item.get("ext") == "mhtml"):
                continue
            if not isinstance(item, dict) or not item.get("format_id"):
                continue
            if any(item.get(key) is None and info.get(key) is not None for key in ("width", "height", "fps", "duration")):
                item = dict(item)
                for key in ("width", "height", "fps", "duration"):
                    if item.get(key) is None and info.get(key) is not None:
                        item[key] = info[key]
            # yt-dlp uses both None (unknown) and the string 'none' (absent).
            # Keeping that distinction is essential for Generic/direct MP4.
            vcodec = item.get("vcodec")
            acodec = item.get("acodec")
            if vcodec is None and acodec is None:
                has_video = has_audio = True
            elif vcodec is None:
                has_video = False
                has_audio = acodec != "none"
            elif acodec is None:
                has_video = vcodec != "none"
                has_audio = False
            else:
                has_video = vcodec != "none"
                has_audio = acodec != "none"
            if has_video and has_audio:
                progressive.append(item)
            elif has_video:
                video_only.append(item)
            elif has_audio:
                audio_only.append(item)

        def bitrate(item: dict[str, Any]) -> float:
            return float(item.get("tbr") or item.get("vbr") or item.get("abr") or 0)

        progressive.sort(key=lambda x: (_number(x.get("height")) or 0, _number(x.get("fps")) or 0, bitrate(x)), reverse=True)
        video_only.sort(key=lambda x: (_number(x.get("height")) or 0, _number(x.get("fps")) or 0, bitrate(x)), reverse=True)
        audio_only.sort(key=lambda x: (bitrate(x), str(x.get("ext") or "")), reverse=True)
        options: list[FormatOption] = []
        seen: set[tuple[Any, ...]] = set()

        def add(item: dict[str, Any], *, selector: str | None = None, audio: bool = False, paired: dict[str, Any] | None = None) -> None:
            size, approximate = _size(item)
            if paired is not None:
                other_size, other_approx = _size(paired)
                if size is not None and other_size is not None:
                    size = size + other_size
                    approximate = approximate or other_approx
                else:
                    size = None
                    approximate = False
            nonlocal oversized
            if size is not None and size > self.max_bytes and not approximate:
                oversized = True
                return
            height = _number(item.get("height"))
            width = _number(item.get("width"))
            fps = _number(item.get("fps"))
            ext = str(item.get("ext") or ("m4a" if audio else "mp4"))
            key = (item.get("format_id"), height, width, fps, ext, audio, bool(paired))
            if key in seen:
                return
            seen.add(key)
            vcodec_value = item.get("vcodec")
            acodec_value = item.get("acodec")
            vcodec = str(vcodec_value) if vcodec_value is not None else "unknown"
            acodec = str(acodec_value) if acodec_value is not None else "unknown"
            if paired is not None:
                paired_codec = paired.get("acodec")
                acodec = str(paired_codec) if paired_codec is not None else "unknown"
            label = _format_label(item, audio=audio)
            if paired is not None:
                label += " + صدا"
            options.append(
                FormatOption(
                    selector=selector or str(item["format_id"]),
                    label=label,
                    format_id=str(item["format_id"]),
                    quality=str(height or (item.get("ext") if not audio else "audio") or "unknown"),
                    height=height,
                    width=width,
                    fps=fps,
                    ext=ext,
                    size_bytes=size,
                    size_is_approx=approximate,
                    has_video=not audio,
                    has_audio=True,
                    video_codec=None if audio else vcodec,
                    audio_codec=acodec,
                    hdr="hdr" in str(item.get("format_note") or "").lower(),
                    kind="audio" if audio else "video",
                    audio_bitrate=_number(item.get("abr") or item.get("tbr")) if audio else None,
                )
            )

        for item in progressive:
            add(item)
        # Separate video/audio is only offered when FFmpeg can really merge it.
        if self.ffmpeg and video_only and audio_only:
            for item in video_only:
                audios = sorted(audio_only, key=lambda a: item.get("ext") == "mp4" and a.get("ext") != "m4a")
                for track in audios:
                    before = len(options)
                    add(item, selector=f"{item['format_id']}+{track['format_id']}", paired=track)
                    if len(options) > before:
                        break
        for item in audio_only:
            add(item, audio=True)
        # A progressive MP4 can also be the audio source: FFmpegExtractAudio
        # will demux its audio stream instead of downloading a fake audio file.
        if not any(x.kind == "audio" for x in options) and progressive:
            add(progressive[0], audio=True)
        # Keep the screen bounded; pagination in the bot handles the rest.
        options.sort(key=lambda x: (x.kind != "video", -(x.height or 0), -(x.fps or 0), -(x.size_bytes or 0)))
        thumbnails = info.get("thumbnails") or []
        thumbnail_url = info.get("thumbnail") or ""
        if not thumbnail_url and thumbnails:
            thumbnail_url = str(thumbnails[-1].get("url") or "")
        subtitles = [
            SubtitleOption(language=str(lang), label=str(lang), formats=tuple(str(x) for x in values))
            for lang, values in (info.get("subtitles") or {}).items()
        ]
        entries: list[dict[str, Any]] = []
        for entry in info.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            entries.append({
                "id": str(entry.get("id") or ""),
                "title": str(entry.get("title") or "بدون عنوان")[:200],
                "webpage_url": str(entry.get("webpage_url") or entry.get("url") or ""),
                "duration": _number(entry.get("duration")),
            })
        if not options and not entries:
            if oversized:
                raise ExtractionError(f"حجم همه فرمت‌ها از سقف {self.max_bytes // 1048576} مگابایت بیشتر است.")
            if video_only and audio_only and not self.ffmpeg:
                raise ExtractionError("برای ترکیب تصویر و صدا FFmpeg لازم است.")
            raise ExtractionError("هیچ فرمت قابل دانلودی در metadata پیدا نشد")
        return VideoMetadata(
            url=url,
            video_id=str(info.get("id") or ""),
            title=str(info.get("title") or "بدون عنوان")[:300],
            extractor=str(info.get("extractor_key") or info.get("extractor") or "generic"),
            webpage_url=str(info.get("webpage_url") or url),
            uploader=str(info.get("uploader") or info.get("channel") or ""),
            duration=_number(info.get("duration")),
            width=_number(info.get("width")),
            height=_number(info.get("height")),
            thumbnail_url=str(thumbnail_url or ""),
            upload_date=str(info.get("upload_date") or ""),
            view_count=_number(info.get("view_count")),
            like_count=_number(info.get("like_count")),
            description=str(info.get("description") or "")[:4000],
            formats=options,
            subtitles=subtitles,
            availability=str(info.get("availability") or "public"),
            is_private=bool(self.cookies_file or info.get("is_private")),
            age_limit=18 if adult_url(url) else _number(info.get("age_limit")),
            playlist_count=len(entries),
            playlist_entries=entries,
        )

    def probe(self, url: str) -> VideoMetadata:
        logger = _QuietLogger()
        opts = self._base_opts(logger)
        opts["skip_download"] = True
        # Flat playlist entries keep metadata extraction bounded; a normal
        # single-video extractor response still contains its formats.
        page = urlsplit(url)
        opts["noplaylist"] = bool(parse_qs(page.query).get("v") or page.hostname == "youtu.be" or page.path.startswith("/shorts/"))
        opts["extract_flat"] = "in_playlist"
        opts["playlistend"] = 100
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if not info:
                    raise ExtractionError("اطلاعات ویدیو دریافت نشد")
                return self._metadata(info, url)
        except ExtractionError:
            raise
        except (DownloadError, OSError, ValueError) as exc:
            code = category(exc)
            inner = getattr(exc, "exc_info", None)
            kind = type(inner[1]).__name__ if inner and inner[1] else type(exc).__name__
            log.warning("probe failed code=%s exception=%s yt-dlp=%s", code, kind, self.version())
            if code == "PARSE" and self.allow_adult and supports_page(url):
                return self._metadata(self._public_page(url), url)
            raise ExtractionError(explain(exc)) from exc

    @staticmethod
    def _public_page(url):
        try:
            return public_info(url)
        except SafeMessage:
            raise
        except Exception as exc:
            raise ExtractionError(explain(exc)) from exc

    async def probe_async(self, url: str) -> VideoMetadata:
        return await asyncio.to_thread(self.probe, url)

    def _output_file(self, outdir: Path, info: dict[str, Any], ydl: Any) -> Path | None:
        candidates: list[Path] = []
        for requested in info.get("requested_downloads") or []:
            if requested.get("filepath"):
                candidates.append(Path(requested["filepath"]))
        if info.get("filepath"):
            candidates.append(Path(info["filepath"]))
        try:
            candidates.append(Path(ydl.prepare_filename(info)))
        except Exception:
            pass
        for candidate in candidates:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        ignored = {".part", ".ytdl", ".srt", ".vtt", ".jpg", ".jpeg", ".webp", ".png"}
        files = [p for p in outdir.rglob("*") if p.is_file() and not re.search(r"\.f[^.]+\.[^.]+$", p.name) and p.suffix.lower() not in ignored and not p.name.endswith(".part")]
        if not files:
            return None
        return max(files, key=lambda p: (p.stat().st_mtime, p.stat().st_size))

    def _run_ffmpeg(self, args: list[str], cancel_event: asyncio.Event | None) -> None:
        if not self.ffmpeg:
            raise FFmpegError("FFmpeg در سرور نصب نیست")
        self._check_cancel(cancel_event)
        try:
            process = subprocess.Popen(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise FFmpegError("اجرای FFmpeg ممکن نشد") from exc
        deadline = time.monotonic() + self.download_timeout
        while process.poll() is None:
            if cancel_event and cancel_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                raise DownloadCancelled("پردازش FFmpeg لغو شد")
            if time.monotonic() > deadline:
                process.kill()
                raise FFmpegError("زمان پردازش FFmpeg به پایان رسید")
            time.sleep(0.2)
        if process.returncode != 0:
            raise FFmpegError("FFmpeg نتوانست فایل را پردازش کند")

    def _ffmpeg_info(self, path: Path) -> tuple[int | None, int | None, int | None]:
        """Fallback when ffprobe is absent but the FFmpeg binary is available."""
        if not self.ffmpeg:
            return None, None, None
        try:
            completed = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-i", str(path)],
                capture_output=True, timeout=30, check=False,
            )
            text = (completed.stdout + completed.stderr).decode("utf-8", "replace")
            duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
            duration = None
            if duration_match:
                hours, minutes, seconds = duration_match.groups()
                duration = int(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
            video_match = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", text)
            width, height = (int(video_match.group(1)), int(video_match.group(2))) if video_match else (None, None)
            return duration, width, height
        except (OSError, subprocess.TimeoutExpired):
            return None, None, None

    def _media_info(self, path: Path, fallback: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
        if not self.ffprobe:
            probed = self._ffmpeg_info(path)
            if any(value is not None for value in probed):
                return probed
            return _number(fallback.get("duration")), _number(fallback.get("width")), _number(fallback.get("height"))
        try:
            completed = subprocess.run(
                [self.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                capture_output=True, timeout=30, check=False,
            )
            if completed.returncode != 0:
                return _number(fallback.get("duration")), _number(fallback.get("width")), _number(fallback.get("height"))
            data = json.loads(completed.stdout)
            duration = _number(data.get("format", {}).get("duration"))
            for stream in data.get("streams", []):
                if stream.get("codec_type") == "video":
                    return duration or _number(stream.get("duration")), _number(stream.get("width")), _number(stream.get("height"))
            return duration, None, None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return _number(fallback.get("duration")), _number(fallback.get("width")), _number(fallback.get("height"))

    def _trim(self, source: Path, destination: Path, start: float, end: float, cancel_event: asyncio.Event | None) -> Path:
        if end <= start:
            raise ValueError("زمان پایان باید بعد از زمان شروع باشد")
        self._run_ffmpeg(
            ["-ss", f"{start:.3f}", "-i", str(source), "-t", f"{end - start:.3f}", "-c", "copy", "-avoid_negative_ts", "make_zero", "-y", str(destination)],
            cancel_event,
        )
        if not destination.is_file() or destination.stat().st_size == 0:
            raise FFmpegError("فایل بریده‌شده ساخته نشد")
        return destination

    def download(
        self,
        url: str,
        outdir: Path,
        option: FormatOption | dict[str, Any],
        *,
        on_progress: ProgressCallback | None = None,
        cancel_event: asyncio.Event | None = None,
        audio_format: str = "original",
        audio_bitrate: int = 192,
        clip_range: tuple[float, float] | None = None,
    ) -> DownloadResult:
        if isinstance(option, dict):
            option = FormatOption(**{k: v for k, v in option.items() if k in FormatOption.__dataclass_fields__})
        if self.recheck_dns:
            validate_url(url, allow_adult=self.allow_adult)
        selector = option.selector or option.format_id
        if not selector:
            raise ExtractionError("شناسه فرمت پایدار در metadata وجود ندارد؛ دوباره probe کنید")
        outdir.mkdir(parents=True, exist_ok=True)
        self._check_cancel(cancel_event)
        started_at = time.monotonic()
        logger = _QuietLogger()
        opts = self._base_opts(logger)
        opts.update({
            "skip_download": False,
            "format": selector,
            "outtmpl": str(outdir / "source.%(ext)s"),
            "max_filesize": self.max_bytes,
            "progress_hooks": [],
        })
        if option.kind == "audio":
            if not self.ffmpeg:
                raise FFmpegError("FFmpeg برای استخراج صدا نصب نیست")
            opts["format"] = selector
            codec = audio_format if audio_format != "original" else "best"
            processor: dict[str, Any] = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": codec,
            }
            if codec != "best":
                processor["preferredquality"] = str(audio_bitrate)
            opts["postprocessors"] = [processor, {"key": "FFmpegMetadata"}]
            opts["merge_output_format"] = "best"
        else:
            # MP4 is preferred for streaming. If the source codecs are not
            # MP4-compatible, keep the original quality in Matroska and let the
            # uploader use sendDocument instead of transcoding silently.
            mp4_codecs = {"avc1", "h264", "mp4a", "aac", "none", "unknown"}
            compatible = str(option.video_codec or "unknown").lower().split(".")[0] in mp4_codecs and str(option.audio_codec or "unknown").lower().split(".")[0] in mp4_codecs
            if option.ext.lower() not in {"mp4", "m4v", "mov"}:
                compatible = False
            opts["merge_output_format"] = "mp4" if compatible else "mkv"

        def hook(info: dict[str, Any]) -> None:
            self._check_cancel(cancel_event)
            if time.monotonic() - started_at > self.download_timeout:
                raise ExtractionError("زمان مجاز دانلود به پایان رسید")
            total = max(info.get("total_bytes") or 0, info.get("downloaded_bytes") or 0)
            if total and int(total) > self.max_bytes:
                raise FileTooLarge("حجم فرمت انتخابی از حد مجاز سرور بیشتر است")
            if on_progress:
                on_progress(info)

        opts["progress_hooks"] = [hook]
        opts["skip_unavailable_fragments"] = False
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                if selector.startswith("html5-") and supports_page(url) and self.allow_adult:
                    info = ydl.process_ie_result(self._public_page(url), download=True)
                else:
                    info = ydl.extract_info(url, download=True)
                self._check_cancel(cancel_event)
                path = self._output_file(outdir, info or {}, ydl)
                if not info:
                    raise ExtractionError("دانلود کامل نشد. سقف حجم فایل و کیفیت انتخابی را بررسی کنید.")
                if path is None:
                    raise ExtractionError("فایل دانلودشده پیدا نشد")
                if path.stat().st_size > self.max_bytes:
                    path.unlink(missing_ok=True)
                    raise FileTooLarge("حجم نهایی فایل از حد مجاز بیشتر است")
                if clip_range:
                    start, end = clip_range
                    trimmed = outdir / f"clip.{path.suffix.lstrip('.') or 'mp4'}"
                    path = self._trim(path, trimmed, start, end, cancel_event)
                duration, width, height = self._media_info(path, info or {})
                size = path.stat().st_size
                if size > self.max_bytes:
                    path.unlink(missing_ok=True)
                    raise FileTooLarge("حجم نهایی فایل از حد مجاز بیشتر است")
                title = str((info or {}).get("title") or option.label or "video")
                extractor = str((info or {}).get("extractor_key") or (info or {}).get("extractor") or "generic")
                result = DownloadResult(
                    path=path,
                    filename=safe_filename(f"{extractor}_{title}{path.suffix}", "video" + path.suffix),
                    title=title[:300],
                    extractor=extractor,
                    duration=duration,
                    width=width,
                    height=height,
                    size_bytes=size,
                    quality=option.quality,
                )
                return result
        except (DownloadCancelled, FileTooLarge):
            raise
        except DownloadError as exc:
            text = str(exc).lower()
            if any(word in text for word in ("max_filesize", "file too large", "filesize", "حجم")):
                raise FileTooLarge("حجم فایل از حد مجاز بیشتر است") from exc
            log.warning("download failed code=%s", category(exc))
            raise ExtractionError(explain(exc)) from exc
        except (OSError, ValueError, FFmpegError) as exc:
            log.warning("download failed (%s)", type(exc).__name__)
            if isinstance(exc, FFmpegError):
                raise
            raise ExtractionError(public_error(exc)) from exc
        finally:
            # Never leave .part files or intermediate audio/video behind.
            for leftover in outdir.rglob("*"):
                if leftover.is_file() and (leftover.name.endswith(".part") or leftover.suffix.lower() == ".ytdl"):
                    leftover.unlink(missing_ok=True)

    async def download_async(self, url: str, outdir: Path, option: FormatOption | dict[str, Any], **kwargs: Any) -> DownloadResult:
        return await asyncio.to_thread(self.download, url, outdir, option, **kwargs)

    async def download_cover(self, metadata: VideoMetadata, outdir: Path) -> Path:
        if not metadata.thumbnail_url:
            raise ExtractionError("برای این ویدیو کاور در دسترس نیست")
        destination = outdir / "cover.jpg"
        try:
            return await download_public_file(
                metadata.thumbnail_url, destination, max_bytes=10 * 1024 * 1024, allow_adult=self.allow_adult
            )
        except Exception as exc:
            raise ExtractionError(public_error(exc)) from exc

    async def download_subtitle(self, url: str, language: str, outdir: Path, fmt: str = "srt") -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", language):
            raise ExtractionError("زبان زیرنویس معتبر نیست")
        logger = _QuietLogger()
        opts = self._base_opts(logger)
        opts.update({
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": False,
            "subtitleslangs": [language],
            "subtitlesformat": fmt if fmt in {"srt", "vtt", "best"} else "srt",
            "outtmpl": str(outdir / "subtitle.%(ext)s"),
            "noplaylist": True,
        })
        try:
            def run() -> Path:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.extract_info(url, download=False)
                files = list(outdir.glob(f"subtitle*.{fmt}")) or list(outdir.glob("subtitle*.srt")) or list(outdir.glob("subtitle*.vtt"))
                if not files:
                    raise ExtractionError("زیرنویس برای این زبان پیدا نشد")
                return max(files, key=lambda p: p.stat().st_mtime)
            return await asyncio.to_thread(run)
        except ExtractionError:
            raise
        except (DownloadError, OSError, ValueError) as exc:
            raise ExtractionError(public_error(exc)) from exc

    def media_info(self, path: Path, fallback: dict[str, Any] | None = None) -> tuple[int | None, int | None, int | None]:
        return self._media_info(path, fallback or {})

    @staticmethod
    def version() -> str:
        return str(getattr(yt_dlp.version, "__version__", "unknown"))

    @staticmethod
    def sites() -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for cls in yt_dlp.list_extractor_classes():
            result.append({"name": str(getattr(cls, "IE_NAME", cls.__name__)), "key": str(getattr(cls, "IE_NAME", cls.__name__))})
        return sorted(result, key=lambda x: x["name"].lower())


def scoped_engine(engine, settings, user_id, chat_id):
    """Never use an operator's authenticated session for a public request."""
    if not getattr(engine, "cookies_file", ""):
        return engine
    if user_id and user_id == chat_id and user_id in settings.admin_ids:
        return engine
    from copy import copy
    anonymous = copy(engine)
    anonymous.cookies_file = ""
    return anonymous
