import functools
import http.server
import threading
import subprocess
from types import SimpleNamespace
import pytest
import yt_dlp
import httpx
from app import source
from app.downloader import Downloader, scoped_engine, ExtractionError, _QuietLogger

PAGE = "https://www.pornhub.com/view_video.php?viewkey=example123"


@pytest.mark.parametrize("reason,expected", [
    ("Sign in to confirm you're not a bot", "VERIFY"),
    ("not available in your country", "GEO"),
    ("HTTP Error 403", "DENIED"),
    ("age verification", "AUTH"),
    ("no video formats found", "PARSE")])
def test_codes(reason, expected):
    err = Exception(reason + " https://secret.invalid/a")
    assert source.category(err) == expected
    assert "secret" not in source.explain(err)


def test_no_fallback_if_verification(monkeypatch):
    def fail(*args, **kwargs):
        raise yt_dlp.utils.DownloadError("Sign in to confirm you're not a bot")
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fail)
    dl = Downloader(allow_adult=True)
    monkeypatch.setattr(dl, "_public_page", lambda url: pytest.fail("unexpected fallback"))
    with pytest.raises(ExtractionError, match="VERIFY"):
        dl.probe(PAGE)


def test_session(tmp_path):
    p = tmp_path / "session"
    p.write_text("# Netscape HTTP Cookie File\n.example.org\tTRUE\t/\tTRUE\t2147483647\ta\tb\n")
    orig = p.read_bytes()
    dl = Downloader(cookies_file=str(p))
    cfg = SimpleNamespace(admin_ids=(7,))
    assert not scoped_engine(dl, cfg, 7, -99).cookies_file
    assert not scoped_engine(dl, cfg, 8, 8).cookies_file
    with yt_dlp.YoutubeDL(scoped_engine(dl, cfg, 7, 7)._base_opts(_QuietLogger())) as ydl:
        assert len(ydl.cookiejar) == 1
    assert p.read_bytes() == orig


def test_public_media(monkeypatch):
    monkeypatch.setattr(source, "validate_url", lambda *a, **k: None)
    def fake(*args, **kwargs):
        from contextlib import nullcontext
        return nullcontext(httpx.Response(200, request=httpx.Request("GET",PAGE),
            headers={"content-type":"text/html"},
            text='<video><source src="https://a.phncdn.com/sample720p.mp4"></video>'))
    monkeypatch.setattr(httpx, "stream", fake)
    assert source.public_info(PAGE)["formats"][0]["height"] == 720


def test_refresh_and_download(tmp_path, monkeypatch):
    dl = Downloader(allow_adult=True)
    if not dl.ffmpeg:
        pytest.skip("needs ffmpeg")
    subprocess.run([dl.ffmpeg, "-loglevel","error","-f","lavfi","-i","color=size=128x128:duration=1",
        "-c:v","libx264", str(tmp_path/"file.mp4")],check=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1",0),
        functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    calls = []
    def fixture(url):
        calls.append(url)
        return dict(id="sample", extractor="PublicHTML5", extractor_key="PublicHTML5",
                    webpage_url=url, title="Video", formats=[dict(format_id="html5-mp4",
                    ext="mp4", url=f"http://127.0.0.1:{server.server_port}/file.mp4")])
    monkeypatch.setattr(dl, "_public_page", fixture)
    def fail(*args,**kwargs):
        raise yt_dlp.utils.DownloadError("Unable to extract metadata")
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fail)
    try:
        info = dl.probe(PAGE)
        result = dl.download(PAGE,tmp_path/"out",info.formats[0])
        assert result.path.read_bytes() == (tmp_path/"file.mp4").read_bytes()
        assert len(calls) == 2
    finally:
        server.shutdown()
        server.server_close()
