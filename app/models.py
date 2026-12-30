"""Small, JSON-serializable domain models (no framework required)."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class FormatOption:
    """A real yt-dlp format or a real video+audio pairing."""

    selector: str
    label: str
    format_id: str
    quality: str
    height: int | None = None
    width: int | None = None
    fps: int | None = None
    ext: str = "mp4"
    size_bytes: int | None = None
    size_is_approx: bool = False
    has_video: bool = True
    has_audio: bool = True
    video_codec: str | None = None
    audio_codec: str | None = None
    hdr: bool = False
    kind: str = "video"  # video or audio
    audio_bitrate: int | None = None

    def size_label(self) -> str:
        if self.size_bytes is None:
            return ""
        value = self.size_bytes / (1024 * 1024)
        prefix = "≈" if self.size_is_approx else ""
        if value >= 1024:
            return f"{prefix}{value / 1024:.1f} GB"
        return f"{prefix}{value:.0f} MB"


@dataclass
class SubtitleOption:
    language: str
    label: str
    formats: tuple[str, ...] = ()


@dataclass
class VideoMetadata:
    url: str
    video_id: str
    title: str
    extractor: str
    webpage_url: str = ""
    uploader: str = ""
    duration: int | None = None
    width: int | None = None
    height: int | None = None
    thumbnail_url: str = ""
    upload_date: str = ""
    view_count: int | None = None
    like_count: int | None = None
    description: str = ""
    formats: list[FormatOption] = field(default_factory=list)
    subtitles: list[SubtitleOption] = field(default_factory=list)
    availability: str = "public"
    is_private: bool = False
    age_limit: int | None = None
    playlist_count: int = 0
    playlist_entries: list[dict[str, Any]] = field(default_factory=list)

    @property
    def cacheable(self) -> bool:
        if self.is_private or self.availability not in {"public", ""}:
            return False
        # Do not share adult/restricted material between users. yt-dlp uses
        # both None and 0 for "no age restriction".
        return not self.age_limit

    def public_dict(self) -> dict[str, Any]:
        """Metadata safe to persist; signed media URLs are intentionally omitted.

        The live object remains in the bot's memory for immediate UI actions.
        A restart re-probes the page instead of reusing expired signed URLs.
        """
        data = asdict(self)
        data["url"] = ""
        data["webpage_url"] = ""
        data["thumbnail_url"] = ""
        data["description"] = re.sub(r"https?://\S+", "[link removed]", data.get("description") or "")
        formats: list[dict[str, Any]] = []
        for item in self.formats:
            value = asdict(item)
            if value["selector"].startswith(("http://", "https://")) or "signature" in value["selector"].lower():
                value["selector"] = ""
                value["format_id"] = ""
            formats.append(value)
        data["formats"] = formats
        data["subtitles"] = [asdict(x) for x in self.subtitles]
        data["playlist_entries"] = [
            {k: v for k, v in entry.items() if k in {"id", "title", "duration"}}
            for entry in self.playlist_entries
        ]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VideoMetadata":
        formats = [FormatOption(**x) for x in data.get("formats", [])]
        subtitles = [SubtitleOption(**x) for x in data.get("subtitles", [])]
        entries = list(data.get("playlist_entries") or [])
        known = {f.name for f in cls.__dataclass_fields__.values()}
        kwargs = {k: v for k, v in data.items() if k in known and k not in {"formats", "subtitles", "playlist_entries"}}
        return cls(formats=formats, subtitles=subtitles, playlist_entries=entries, **kwargs)


@dataclass
class DownloadResult:
    path: Path
    filename: str
    title: str
    extractor: str
    duration: int | None
    width: int | None
    height: int | None
    size_bytes: int
    quality: str
    file_id: str = ""
    file_type: str = "video"

    @property
    def size_mb(self) -> float:
        return self.size_bytes / (1024 * 1024)


@dataclass
class Job:
    id: str
    user_id: int
    chat_id: int
    url: str
    status: str = "queued"  # probing, waiting_quality, queued, downloading, uploading, done, cancelled, error
    message_id: int | None = None
    reply_to_message_id: int | None = None
    selected: dict[str, Any] | None = None
    audio_option: dict[str, Any] | None = None
    clip_range: list[float] | None = None
    metadata: dict[str, Any] | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    error: str = ""
    page: int = 0
    preferred_quality: str = "best"
    # Remote worker fields are persisted without any media URLs or tokens.
    remote: bool = False
    worker_id: str = ""
    cancel_requested: bool = False
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)

    def public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("cancel_event", None)
        # Format selectors can be expiring direct media URLs.  Persist only
        # stable format identifiers, never signed media URLs.
        for key in ("selected", "audio_option"):
            value = data.get(key)
            if not isinstance(value, dict):
                continue
            value = dict(value)
            for field_name in ("selector", "format_id"):
                field_value = str(value.get(field_name) or "")
                if field_value.startswith(("http://", "https://")) or "signature" in field_value.lower():
                    value[field_name] = ""
            data[key] = value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        known = {f.name for f in cls.__dataclass_fields__.values()}
        kwargs = {k: v for k, v in data.items() if k in known and k != "cancel_event"}
        return cls(**kwargs)


@dataclass
class UserSettings:
    user_id: int
    language: str = "fa"
    default_quality: str = "best"
    auto_download: bool = False
    delivery_mode: str = "video"  # video or document
    audio_format: str = "mp3"
    show_progress: bool = True
    send_cover: bool = False
    send_subtitles: bool = False
    subtitle_language: str = ""
    save_history: bool = True
    notify: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_row(cls, row: dict[str, Any] | None, user_id: int) -> "UserSettings":
        if not row:
            return cls(user_id=user_id)
        return cls(
            user_id=user_id,
            language=row.get("language") or "fa",
            default_quality=row.get("default_quality") or "best",
            auto_download=bool(row.get("auto_download", False)),
            delivery_mode=row.get("delivery_mode") or "video",
            audio_format=row.get("audio_format") or "mp3",
            show_progress=bool(row.get("show_progress", True)),
            send_cover=bool(row.get("send_cover", False)),
            send_subtitles=bool(row.get("send_subtitles", False)),
            subtitle_language=row.get("subtitle_language") or "",
            save_history=bool(row.get("save_history", True)),
            notify=bool(row.get("notify", True)),
        )
