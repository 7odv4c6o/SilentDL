from __future__ import annotations

from app.models import FormatOption, Job, VideoMetadata
from app.screens import preferred_format


def test_public_metadata_removes_signed_urls() -> None:
    metadata = VideoMetadata(
        url="https://example.com/private", video_id="v", title="title", extractor="generic",
        webpage_url="https://example.com/private", thumbnail_url="https://cdn.example/cover?signature=secret",
        description="read https://example.com/a?signature=secret",
        formats=[FormatOption(selector="https://cdn.example/v?signature=secret", format_id="x", label="x", quality="x")],
        playlist_entries=[{"id": "1", "title": "entry", "webpage_url": "https://example.com/entry"}],
    )
    data = metadata.public_dict()
    assert data["url"] == data["webpage_url"] == data["thumbnail_url"] == ""
    assert "signature" not in data["description"]
    assert data["formats"][0]["selector"] == ""
    assert "webpage_url" not in data["playlist_entries"][0]


def test_cacheability_uses_real_privacy_and_age_fields() -> None:
    base = dict(url="", video_id="v", title="t", extractor="e")
    assert VideoMetadata(**base, age_limit=0).cacheable
    assert not VideoMetadata(**base, is_private=True).cacheable
    assert not VideoMetadata(**base, availability="subscriber_only").cacheable
    assert not VideoMetadata(**base, age_limit=18).cacheable


def test_job_public_dict_removes_signed_format_selector() -> None:
    job = Job(
        id="j", user_id=1, chat_id=1, url="https://example.com/v",
        selected={"selector": "https://cdn.example/v?signature=secret", "format_id": "stable"},
    )
    data = job.public_dict()
    assert data["selected"]["selector"] == ""
    assert data["selected"]["format_id"] == "stable"


def test_default_quality_selects_real_lower_format() -> None:
    formats = [
        FormatOption(selector="1080", format_id="1080", label="1080p", quality="1080", kind="video", height=1080),
        FormatOption(selector="720", format_id="720", label="720p", quality="720", kind="video", height=720),
        FormatOption(selector="360", format_id="360", label="360p", quality="360", kind="video", height=360),
    ]
    assert preferred_format(formats, "720").format_id == "720"
    assert preferred_format(formats, "best").format_id == "1080"
    assert preferred_format(formats, "360").format_id == "360"
