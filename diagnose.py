"""Run on the actual download host. No Telegram token needed."""
import argparse
import sys
import subprocess
from importlib.metadata import version, PackageNotFoundError
from app.config import Settings
from app.downloader import Downloader, _QuietLogger
from app.security import validate_url, public_error


def main():
    parser = argparse.ArgumentParser(description="SilentDL metadata test (no media download)")
    parser.add_argument("url", nargs="?")
    args = parser.parse_args()
    cfg = Settings.from_env()
    dl = Downloader(max_file_size_mb=cfg.upload_limit_mb, cookies_file=cfg.cookies_file,
                    allow_adult=cfg.enable_adult_sources)
    print("mode", cfg.bot_mode, "remote", cfg.remote_downloads, "adult", dl.allow_adult,
          "limit MiB", cfg.upload_limit_mb, "FFmpeg", bool(dl.ffmpeg))
    for pkg in ("yt-dlp", "yt-dlp-ejs", "deno"):
        try:
            print(pkg, version(pkg))
        except PackageNotFoundError:
            print(pkg, "not installed")
    runtime = dl._base_opts(_QuietLogger()).get("js_runtimes", {}).get("deno", {}).get("path")
    try:
        if runtime:
            print(subprocess.check_output([runtime, "--version"], timeout=8, text=True).splitlines()[0])
        else:
            print("Deno executable missing")
    except (OSError, subprocess.SubprocessError):
        print("Deno executable unavailable")
    if args.url:
        try:
            url = validate_url(args.url, allow_adult=dl.allow_adult)
            info = dl.probe(url)
            count = sum(x.kind == "video" for x in info.formats)
            print(info.extractor, "video options", count, "audio options", len(info.formats)-count)
            return 0 if count or info.playlist_entries else 2
        except Exception as exc:
            print(type(exc).__name__, public_error(exc))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
