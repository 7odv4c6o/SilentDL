from __future__ import annotations

import asyncio
import functools
import http.server
import subprocess
import threading
from pathlib import Path

import pytest

from app.downloader import Downloader, DownloadCancelled, find_ffmpeg


def test_generic_mp4_metadata_distinguishes_unknown_codecs() -> None:
    downloader = Downloader(max_file_size_mb=5)
    info = {
        "id": "direct", "title": "Direct", "extractor_key": "Generic", "url": "https://example.com/a.mp4",
        "formats": [{"format_id": "mp4", "url": "https://example.com/a.mp4", "ext": "mp4", "vcodec": None}],
    }
    metadata = downloader._metadata(info, info["url"])
    assert {x.kind for x in metadata.formats} == {"video", "audio"}
    assert all(x.selector == "mp4" for x in metadata.formats)


def test_cancel_before_network() -> None:
    async def run() -> None:
        event = asyncio.Event()
        event.set()
        downloader = Downloader(max_file_size_mb=1)
        with pytest.raises(DownloadCancelled):
            await downloader.download_async("https://example.com/a.mp4", Path("/tmp/unused-silentdl"), {"selector": "best", "format_id": "best", "label": "x", "quality": "best", "kind": "video"}, cancel_event=event)
    asyncio.run(run())


def test_real_local_mp4_download_audio_and_clip(tmp_path: Path) -> None:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    video = tmp_path / "sample.mp4"
    subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
        "testsrc=size=320x240:rate=10", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:v", "libx264",
        "-c:a", "aac", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-y", str(video),
    ], check=True, capture_output=True)

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/sample.mp4"

    async def run() -> None:
        downloader = Downloader(max_file_size_mb=5)
        metadata = await downloader.probe_async(url)
        assert metadata.formats
        video_option = next(x for x in metadata.formats if x.kind == "video")
        output = tmp_path / "download"
        result = await downloader.download_async(url, output, video_option)
        assert result.path.is_file() and result.size_bytes > 0
        assert result.duration == 2 and result.width == 320 and result.height == 240
        audio_option = next(x for x in metadata.formats if x.kind == "audio")
        audio = await downloader.download_async(url, tmp_path / "audio", audio_option, audio_format="mp3", audio_bitrate=128)
        assert audio.path.suffix == ".mp3" and audio.size_bytes > 0
        clipped = await downloader.download_async(url, tmp_path / "clip", video_option, clip_range=(0.5, 1.5))
        assert clipped.path.is_file() and clipped.size_bytes > 0

    try:
        asyncio.run(run())
    finally:
        server.shutdown()
        server.server_close()
