import asyncio
import pytest
import httpx
from app.worker import AltareWorker
from app.config import Settings
from app.security import url_syntax, UnsafeURLError, public_error
from app.downloader import Downloader, ExtractionError
from app.models import VideoMetadata
from yt_dlp.extractor.youtube import YoutubeIE
from yt_dlp.extractor.pornhub import PornHubIE

YT = "https://www.youtube.com/watch?v=qtO3tSGCAlw"
PH = "https://www.pornhub.com/view_video.php?viewkey=68923716651ba"


def test_samples():
    assert YoutubeIE.suitable(url_syntax(YT))
    with pytest.raises(UnsafeURLError):
        url_syntax(PH)
    assert PornHubIE.suitable(url_syntax(PH, allow_adult=True))


def test_size_aware_pairing():
    dl = Downloader(max_file_size_mb=1)
    dl.ffmpeg = "ffmpeg"
    formats = [
        dict(format_id="137", vcodec="avc1.640028", acodec="none", ext="mp4", filesize=900000),
        dict(format_id="141", vcodec="none", acodec="mp4a.40.2", ext="m4a", filesize=300000, abr=256),
        dict(format_id="140", vcodec="none", acodec="mp4a.40.2", ext="m4a", filesize=120000, abr=128)]
    info = dl._metadata({"formats": formats}, YT)
    assert info.formats[0].selector == "137+140"
    assert info.formats[0].size_bytes == 1020000


def test_estimated_size_and_cache():
    dl = Downloader(max_file_size_mb=1)
    fmt = dict(format_id="hls", ext="mp4", filesize_approx=2000000)
    info = dl._metadata({"formats":[fmt]}, PH)
    assert info.formats[0].size_is_approx and not info.cacheable
    fmt["filesize"] = 2000000
    with pytest.raises(ExtractionError, match="حجم"):
        dl._metadata({"formats":[fmt]}, PH)


@pytest.mark.parametrize("msg,key", [("webpage: HTTP 403", "محدود"), ("certificate_verify_failed", "TLS"),
                                    ("not a bot", "انسانی"), ("signature extraction failed", "Deno")])
def test_errors(msg, key):
    error = ExtractionError(public_error(Exception(msg + " https://secret.invalid")))
    assert key in public_error(error) and "secret" not in public_error(error)


def test_authenticated_worker_probe(tmp_path, monkeypatch):
    async def run():
        worker = AltareWorker(Settings(bot_token="test", worker_api_token="test", port=0,
            main_api_url="https://main.example", temp_directory=tmp_path))
        async def fake_probe(url):
            return VideoMetadata(url=url, video_id="x", title="sample", extractor="Youtube")
        async def fake_check(url, **kwargs):
            return url_syntax(url, **kwargs)
        monkeypatch.setattr("app.worker.validate_url_async", fake_check)
        monkeypatch.setattr(worker.downloader, "probe_async", fake_probe)
        worker.start_server()
        try:
            endpoint = f"http://127.0.0.1:{worker.server.server_port}/api/v1/probe"
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.post(endpoint, json={"url":YT})).status_code == 401
                client.headers["Authorization"] = "Bearer test"
                data = (await client.post(endpoint, json={"url":YT})).json()
                assert VideoMetadata.from_dict(data["metadata"]).url == YT
                assert "error" in (await client.post(endpoint, json={"url":PH})).json()
        finally:
            await worker.stop()
    asyncio.run(run())
