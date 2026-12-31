"""Public HTML5 media fallback and non-sensitive extractor diagnostics."""
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit, parse_qs

import httpx
from .security import SafeMessage, validate_url, public_error


def category(exc):
    text = str(exc).lower()
    for code, patterns in (
        ("VERIFY", ("not a bot", "not a robot", "captcha", "human verification")),
        ("GEO", ("geo-restricted", "geographic", "in your country", "in your region", "geo restricted")),
        ("AUTH", ("is locked", "private video", "sign in", "login", "age verification", "age-restricted", "drm")),
        ("TLS", ("certificate_verify_failed", "certificate verify failed")),
        ("RATE", ("429", "too many requests")),
        ("DENIED", ("403", "401", "forbidden", "access denied", "blocked", "451 ")),
        ("GONE", ("404", "removed", "deleted")),
        ("SITE", ("pornhub said:", "redirection detected")),
        ("JS", ("javascript runtime", "signature extraction", "challenge solving", "n challenge")),
        ("DNS", ("name resolution", "getaddrinfo", "name or service not known")),
        ("TIMEOUT", ("timeout", "timed out")),
        ("FORMAT", ("requested format",)),
        ("PARSE", ("unable to extract", "no video formats", "no formats found", "failed to parse", "unable to find", "mediastring")),
    ):
        if any(x in text for x in patterns):
            return code
    return "UNKNOWN"


def explain(exc):
    code = category(exc)
    messages = {
        "VERIFY": "سایت تأیید انسانی می‌خواهد. دانلود خودکار از این سرور فعلاً ممکن نیست.",
        "GEO": "سایت این ویدیو را در محل سرور ارائه نمی‌کند.",
        "AUTH": "این محتوا محدود است یا به مجوز دسترسی نیاز دارد.",
        "SITE": "سایت صفحه ویدیو را با پیام خطا یا تغییر مسیر برگرداند.",
        "RATE": "تعداد درخواست‌ها زیاد بوده است. بعداً امتحان کنید.",
        "DENIED": "سایت دسترسی سرور را رد کرده است.",
        "PARSE": "صفحه دریافت شد ولی فرمت ویدیویی قابل استخراج نبود.",
        "DNS": "سرور نتوانست نام دامنه را پیدا کند.",
        "TIMEOUT": "زمان پاسخ‌گویی سایت تمام شد.",
    }
    return f"[{code}] {messages.get(code, public_error(exc))}"


def supports_page(url):
    p = urlsplit(url)
    return (p.scheme == "https" and p.hostname in {"pornhub.com", "www.pornhub.com"}
            and p.path == "/view_video.php" and bool(re.fullmatch(
                r"[a-zA-Z0-9_-]{1,80}", parse_qs(p.query).get("viewkey", [""])[0])))


class Player(HTMLParser):
    def __init__(self):
        super().__init__()
        self.players = []
        self.active = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "video":
            self.active = []
            self.players.append(self.active)
        if self.active is not None and tag in {"source", "video"} and values.get("src"):
            self.active.append(values["src"])

    def handle_endtag(self, tag):
        if tag == "video":
            self.active = None


def public_info(url):
    if not supports_page(url):
        raise SafeMessage("[PAGE] لینک صفحه معتبر نیست.")
    validate_url(url, allow_adult=True)
    with httpx.stream("GET", url, timeout=12, follow_redirects=False) as response:
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", "").lower():
            raise SafeMessage("[PAGE] پاسخ سایت صفحه HTML نیست.")
        body = bytearray()
        for block in response.iter_bytes(65536):
            if len(body) + len(block) > 4_000_000:
                raise SafeMessage("[PAGE] حجم صفحه بیش از حد مجاز است.")
            body.extend(block)
    html = body.decode("utf-8", "replace")
    if re.search(r'(?i)age.verification|captcha|access denied|geoBlocked|private.video|verify you are human', html):
        raise SafeMessage("[RESTRICTED] سایت دسترسی عمومی به این صفحه را تأیید نکرد.")
    parser = Player()
    parser.feed(html)
    formats = []
    if len(parser.players) == 1:
        for src in dict.fromkeys(parser.players[0]):
            media = urljoin(url, src)
            p = urlsplit(media)
            if p.scheme != "https" or not p.path.lower().endswith(".mp4"):
                continue
            if not any((p.hostname or "") == h or (p.hostname or "").endswith("." + h)
                       for h in ("pornhub.com", "phncdn.com")):
                continue
            validate_url(media, allow_adult=True)
            height = re.search(r'(?:^|[^0-9])(\d{3,4})p', p.path)
            if height is None and len(parser.players[0]) > 1:
                continue
            key = "html5-" + (height[1] if height else "mp4")
            if not any(f["format_id"] == key for f in formats):
                formats.append(dict(url=media, ext="mp4", format_id=key,
                                    height=int(height[1]) if height else None))
    if not formats:
        raise SafeMessage("[NO_PUBLIC_MEDIA] ویدیوی MP4 عمومی و قابل تشخیص در صفحه پیدا نشد.")
    return dict(id=parse_qs(urlsplit(url).query)["viewkey"][0], title="Video",
                webpage_url=url, extractor="PublicHTML5", extractor_key="PublicHTML5",
                formats=formats, age_limit=18)
