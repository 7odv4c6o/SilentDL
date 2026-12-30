"""Persian Rich Message screens for SilentDL."""
from __future__ import annotations

from typing import Any, Iterable, Sequence

from .config import Settings
from .models import DownloadResult, FormatOption, Job, UserSettings, VideoMetadata
from .rich_ui import (
    Button,
    RichMediaBuilder,
    RichMessageBuilder as ui,
    RichProgressBuilder,
    Screen,
    button,
    esc,
    url_button,
)
from .security import url_syntax


def duration_text(seconds: int | None) -> str:
    if not seconds or seconds < 0:
        return ""
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def number_text(value: int | None) -> str:
    if value is None:
        return ""
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return str(value)


def date_text(value: str) -> str:
    if not value or len(value) < 8:
        return ""
    return f"{value[:4]}/{value[4:6]}/{value[6:8]}"


def size_text(value: int | None) -> str:
    if value is None:
        return ""
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.2f} GB"
    return f"{value / 1024 ** 2:.1f} MB"


def _rows(*groups: Sequence[Button]) -> list[list[Button]]:
    return [list(group) for group in groups if group]


def home_screen(settings: Settings, *, is_admin: bool = False) -> Screen:
    body = "".join([
        ui.heading("⚡ SilentDL"),
        ui.paragraph("One Link. Unlimited Possibilities."),
        ui.paragraph("به دنیای دانلود بدون دردسر خوش اومدی! لینک ویدیوی مورد نظرت رو بفرست تا با کیفیت دلخواهت برات دانلودش کنم."),
        ui.table([
            ("🚀", "دانلود سریع و مستقیم"),
            ("🎬", "کیفیت‌های واقعی منبع"),
            ("🎧", "استخراج صدا"),
            ("📦", "پاک‌سازی خودکار فایل موقت"),
        ], headers=("", "امکان"), bordered=False, compact=True),
        ui.paragraph("منتظر لینکتم... برای دانلود نیازی به کلیک روی دکمه نیست."),
    ])
    navigation = [
        button("📥 دانلود جدید", "nav:new", "primary"),
        button("👤 حساب کاربری", "nav:profile"),
        button("📂 دانلودهای من", "nav:history"),
        button("⚙️ تنظیمات", "nav:settings"),
        button("🌐 سایت‌های پشتیبانی‌شده", "nav:sites"),
        button("📚 راهنما", "nav:help"),
    ]
    rows = _rows(navigation[:1], navigation[1:3], navigation[3:5], navigation[5:6])
    if settings.support_username:
        rows.append([url_button("💬 پشتیبانی", f"https://t.me/{settings.support_username}")])
    if is_admin:
        rows.append([button("🛡 پنل مدیریت", "admin:home", "primary")])
    return Screen(body=body, rows=rows)


def help_screen() -> Screen:
    body = "".join([
        ui.heading("📚 راهنمای SilentDL"),
        ui.table([
            ("/start", "صفحه اصلی"),
            ("/help", "این راهنما"),
            ("/quality", "کیفیت پیش‌فرض"),
            ("/status", "وضعیت دانلودها"),
            ("/cancel", "لغو دانلود جاری"),
            ("/admin", "پنل مدیر (فقط ADMIN_IDS)"),
        ], headers=("دستور", "کاربرد")),
        ui.details("نکات مهم", "".join([
            ui.paragraph("فقط یک لینک عمومی HTTP/HTTPS بفرستید؛ چند لینک در یک پیام هم قابل دریافت است."),
            ui.paragraph("حجم فایل و درصد پیشرفت از اطلاعات واقعی yt-dlp خوانده می‌شوند. اگر حجم نامشخص باشد، درصد ساختگی نمایش داده نمی‌شود."),
            ui.paragraph("فایل بعد از ارسال، لغو یا خطا از پوشه موقت سرور حذف می‌شود."),
        ])),
        ui.quote("دانلود محتوا باید مطابق قوانین محل زندگی و شرایط استفاده از سایت منبع باشد."),
    ])
    return Screen(body=body, rows=_rows([button("📥 دانلود جدید", "nav:new", "primary")], [button("🏠 خانه", "nav:home")]))


def sites_screen(sites: Sequence[dict[str, str]], total: int) -> Screen:
    shown = list(sites[:36])
    rows = [(x.get("name", ""), "yt-dlp extractor") for x in shown]
    body = "".join([
        ui.heading("🌐 سایت‌های پشتیبانی‌شده"),
        ui.paragraph(f"yt-dlp در این نسخه {total} extractor شناسایی کرده است. پشتیبانی واقعی به نسخه extractor و دسترسی سایت منبع بستگی دارد."),
        ui.table(rows, headers=("نام", "منبع"), compact=True) if rows else ui.paragraph("فهرست extractorها دریافت نشد."),
        ui.details("پشتیبانی عمومی", ui.paragraph("در صورت نبود extractor اختصاصی، Generic Extractor و لینک مستقیم فایل توسط yt-dlp امتحان می‌شوند. این Guarantee صددرصدی برای همه سایت‌ها نیست.")),
    ])
    return Screen(body=body, rows=_rows([button("🏠 خانه", "nav:home")], [button("📚 راهنما", "nav:help")]))


def profile_screen(user: dict[str, Any], settings: UserSettings) -> Screen:
    rows = [
        ("👤 نام", user.get("first_name") or user.get("username") or "کاربر تلگرام"),
        ("🆔 شناسه", str(user.get("user_id", ""))),
        ("📥 دانلودهای امروز", str(user.get("daily_count", 0))),
        ("📦 حجم امروز", size_text(int(user.get("daily_bytes") or 0))),
        ("📦 حجم کل", size_text(int(user.get("total_bytes") or 0))),
        ("🎬 کیفیت پیش‌فرض", settings.default_quality),
        ("📤 نوع ارسال", "ویدیو" if settings.delivery_mode == "video" else "فایل"),
    ]
    body = "".join([
        ui.heading("👤 حساب کاربری"),
        ui.table(rows, headers=("مشخصات", "مقدار"), striped=True),
        ui.paragraph("همه اعداد از دیتابیس SQLite خوانده می‌شوند."),
    ])
    return Screen(body=body, rows=_rows(
        [button("📂 تاریخچه", "nav:history"), button("⚙️ تنظیمات", "nav:settings")],
        [button("🏠 خانه", "nav:home")],
    ))


def history_screen(items: Sequence[dict[str, Any]]) -> Screen:
    if not items:
        body = ui.heading("📂 دانلودهای من") + ui.paragraph("هنوز دانلودی در تاریخچه ثبت نشده است.")
        rows = _rows([button("📥 دانلود جدید", "nav:new", "primary")], [button("🏠 خانه", "nav:home")])
        return Screen(body=body, rows=rows)
    buttons: list[list[Button]] = []
    table_rows: list[tuple[str, str]] = []
    for item in items:
        title = str(item.get("title") or "بدون عنوان")
        table_rows.append((title[:45], size_text(int(item.get("file_size") or 0))))
        if item.get("url"):
            buttons.append([button(f"↻ {title[:28]}", f"history:again:{item['id']}")])
    body = ui.heading("📂 دانلودهای من") + ui.table(table_rows, headers=("عنوان", "حجم"), compact=True)
    if buttons:
        body += ui.paragraph("برای دانلود مجدد یکی از عنوان‌ها را انتخاب کنید:")
    rows = buttons[:4] + [[button("🏠 خانه", "nav:home")]]
    return Screen(body=body, rows=rows)


def settings_screen(settings: UserSettings) -> Screen:
    def state(value: bool) -> str:
        return "🟢 فعال" if value else "🔴 غیرفعال"
    body = "".join([
        ui.heading("⚙️ تنظیمات شخصی"),
        ui.table([
            ("کیفیت پیش‌فرض", settings.default_quality),
            ("دانلود خودکار", state(settings.auto_download)),
            ("نوع ارسال", "ویدیو" if settings.delivery_mode == "video" else "فایل"),
            ("نمایش پیشرفت", state(settings.show_progress)),
            ("ارسال کاور", state(settings.send_cover)),
            ("ذخیره تاریخچه", state(settings.save_history)),
        ], headers=("تنظیم", "مقدار"), striped=True),
        ui.paragraph("تغییرات بلافاصله در دیتابیس ذخیره می‌شوند."),
    ])
    rows = _rows(
        [button("🏆 بهترین", "setq:best", "primary"), button("720p", "setq:720"), button("480p", "setq:480"), button("360p", "setq:360"), button("🎧 صدا", "setq:audio")],
        [button(state(settings.auto_download) + " دانلود خودکار", "toggle:auto"), button("📤 " + ("ویدیو" if settings.delivery_mode == "video" else "فایل"), "toggle:delivery")],
        [button(state(settings.show_progress) + " پیشرفت", "toggle:progress"), button(state(settings.send_cover) + " کاور", "toggle:cover")],
        [button(state(settings.save_history) + " تاریخچه", "toggle:history"), button("🗑 پاک کردن تاریخچه", "history:clear", "danger")],
        [button("❌ حذف اطلاعات حساب", "account:delete", "danger")],
        [button("🏠 بازگشت", "nav:home")],
    )
    return Screen(body=body, rows=rows)


def _metadata_table(metadata: VideoMetadata) -> str:
    rows: list[tuple[str, str]] = []
    values = [
        ("🌐 منبع", metadata.extractor),
        ("👤 منتشرکننده", metadata.uploader),
        ("🆔 Video ID", metadata.video_id),
        ("⏱ مدت زمان", duration_text(metadata.duration)),
        ("👁 بازدید", number_text(metadata.view_count)),
        ("❤️ لایک", number_text(metadata.like_count)),
        ("📅 تاریخ انتشار", date_text(metadata.upload_date)),
        ("🎥 ابعاد", f"{metadata.width}×{metadata.height}" if metadata.width and metadata.height else ""),
    ]
    rows.extend((label, value) for label, value in values if value)
    return ui.table(rows, headers=("مشخصات", "مقدار"), striped=True, compact=True) if rows else ""


def preferred_format(formats: Sequence[FormatOption], quality: str) -> FormatOption | None:
    if not formats:
        return None
    if quality == "audio":
        return next((x for x in formats if x.kind == "audio"), None)
    videos = [x for x in formats if x.kind == "video"]
    if not videos:
        return formats[0]
    if quality == "best":
        return videos[0]
    try:
        target = int(quality)
    except ValueError:
        return videos[0]
    eligible = [x for x in videos if x.height is not None and x.height <= target]
    if eligible:
        return eligible[0]
    # If the source has no format at/below the requested height, choose the
    # lowest real video instead of inventing a format.
    return min(videos, key=lambda x: x.height if x.height is not None else 10**9)


def _format_button(job: Job, index: int, option: FormatOption, preferred: bool = False) -> Button:
    size = option.size_label()
    label = option.label + (f" • {size}" if size else "")
    action = "audiofmt" if option.kind == "audio" else "fmt"
    return button(label, f"{action}:{job.id}:{index}", "success" if preferred else "primary")


def quality_screen(job: Job, metadata: VideoMetadata, *, allow_adult: bool = False) -> Screen:
    if metadata.playlist_entries:
        return playlist_screen(job, metadata)
    body_parts = [ui.heading("🎬 " + metadata.title)]
    media_parts: list[Any] = []
    if metadata.thumbnail_url and (metadata.age_limit or 0) < 18:
        try:
            url_syntax(metadata.thumbnail_url, allow_adult=allow_adult)
        except ValueError:
            pass
        else:
            markup, binding = RichMediaBuilder.photo(metadata.thumbnail_url, caption=metadata.title[:200])
            body_parts.append(markup)
            if binding:
                media_parts.append(binding)
    body_parts.append(_metadata_table(metadata))
    if metadata.description:
        body_parts.append(ui.details("📝 توضیحات", ui.paragraph(metadata.description)))
    body_parts.append(ui.heading("📥 کیفیت مورد نظرت رو انتخاب کن"))
    options = metadata.formats
    if options and not any(x.kind == "video" for x in options):
        body_parts.append(ui.paragraph("فقط صدا قابل دریافت است. سقف حجم، نصب FFmpeg و دسترسی به فرمت‌های تصویر را بررسی کنید."))
    page_size = 8
    page_count = max(1, (len(options) + page_size - 1) // page_size)
    job.page = max(0, min(job.page, page_count - 1))
    start = job.page * page_size
    page_options = list(enumerate(options[start:start + page_size], start=start))
    preferred = preferred_format(options, job.preferred_quality)
    preferred_index = next((i for i, x in enumerate(options) if x is preferred), -1)
    rows: list[list[Button]] = []
    for index in range(0, len(page_options), 2):
        rows.append([_format_button(job, i, option, preferred=i == preferred_index) for i, option in page_options[index:index + 2]])
    if page_count > 1:
        nav: list[Button] = []
        if job.page > 0:
            nav.append(button("‹ صفحه قبل", f"fmtpage:{job.id}:{job.page - 1}"))
        nav.append(button(f"صفحه {job.page + 1}/{page_count}", f"fmtpage:{job.id}:{job.page}", "link"))
        if job.page + 1 < page_count:
            nav.append(button("صفحه بعد ›", f"fmtpage:{job.id}:{job.page + 1}"))
        rows.append(nav)
    actions: list[Button] = []
    if any(x.kind == "audio" for x in options):
        actions.append(button("🎧 استخراج صدا", f"audio:{job.id}"))
    if metadata.thumbnail_url:
        actions.append(button("🖼 دریافت کاور", f"cover:{job.id}"))
    if metadata.subtitles:
        actions.append(button("💬 زیرنویس", f"subs:{job.id}"))
    if metadata.duration:
        actions.append(button("✂️ برش ویدیو", f"clip:{job.id}"))
    if actions:
        rows.append(actions[:4])
    rows.append([button("❌ لغو عملیات", f"cancel:{job.id}", "danger"), button("🏠 خانه", "nav:home")])
    return Screen(body="".join(body_parts), rows=rows, media=media_parts)


def playlist_screen(job: Job, metadata: VideoMetadata) -> Screen:
    entries = metadata.playlist_entries[:12]
    rows = [[button(f"{i + 1}. {entry.get('title', 'بدون عنوان')[:38]}", f"playlist:{job.id}:{i}")] for i, entry in enumerate(entries)]
    rows.append([button("❌ لغو", f"cancel:{job.id}", "danger"), button("🏠 خانه", "nav:home")])
    body = ui.heading("📃 playlist واقعی") + ui.paragraph(f"{metadata.playlist_count} آیتم شناسایی شد؛ فقط آیتم انتخابی دانلود می‌شود.")
    body += ui.table([(str(i + 1), str(x.get("title", ""))[:60]) for i, x in enumerate(entries)], headers=("#", "عنوان"), compact=True)
    return Screen(body=body, rows=rows)


def prompt_screen(title: str, text: str) -> Screen:
    return Screen(
        body=ui.heading(title) + ui.paragraph(text),
        rows=_rows([button("🏠 خانه", "nav:home"), button("📚 راهنما", "nav:help")]),
    )


def confirm_screen(title: str, text: str, confirm_data: str, confirm_label: str) -> Screen:
    return Screen(
        body=ui.heading(title) + ui.paragraph(text),
        rows=_rows(
            [button(confirm_label, confirm_data, "danger")],
            [button("❌ انصراف", "nav:home"), button("🔙 بازگشت", "nav:settings")],
        ),
    )


def audio_screen(job: Job, metadata: VideoMetadata) -> Screen:
    indexed = [(i, x) for i, x in enumerate(metadata.formats) if x.kind == "audio"]
    rows = [
        [button(f"{i + 1}. {option.label}" + (f" • {option.size_label()}" if option.size_label() else ""), f"audiofmt:{job.id}:{index}")]
        for i, (index, option) in enumerate(indexed[:8])
    ]
    rows.append([button("🔙 بازگشت به کیفیت", f"quality:{job.id}")])
    body = ui.heading("🎧 استخراج صدا") + ui.paragraph(" فقط فرمت‌های صوتی واقعی منبع نمایش داده می‌شوند.")
    body += ui.table([(str(i + 1), x.label) for i, (_, x) in enumerate(indexed[:8])], headers=("#", "فرمت"), compact=True)
    return Screen(body=body, rows=rows)


def audio_codec_screen(job: Job, option: FormatOption) -> Screen:
    codecs = [("original", "🎵 کیفیت اصلی", 0), ("mp3", "MP3 320", 320), ("mp3", "MP3 256", 256), ("mp3", "MP3 192", 192), ("mp3", "MP3 128", 128), ("m4a", "M4A", 0), ("aac", "AAC", 0), ("opus", "OPUS", 0), ("wav", "WAV", 0), ("flac", "FLAC", 0)]
    rows: list[list[Button]] = []
    for index in range(0, len(codecs), 2):
        group: list[Button] = []
        for codec, label, bitrate in codecs[index:index + 2]:
            group.append(button(label, f"audiocodec:{job.id}:{codec}:{bitrate}", "success" if codec == "original" else "primary"))
        rows.append(group)
    rows.append([button("🔙 بازگشت", f"audio:{job.id}")])
    body = ui.heading("⚙️ فرمت و کیفیت صدا") + ui.paragraph(f"منبع صوتی: {option.label}")
    body += ui.paragraph("تبدیل به بیت‌ریت بالاتر کیفیت منبع را افزایش نمی‌دهد؛ فقط فرمت خروجی تغییر می‌کند.")
    return Screen(body=body, rows=rows)


def subtitle_screen(job: Job, metadata: VideoMetadata) -> Screen:
    rows = [
        [button(f"💬 {item.language}", f"sub:{job.id}:{i}")]
        for i, item in enumerate(metadata.subtitles[:8])
    ]
    rows.append([button("🔙 بازگشت به کیفیت", f"quality:{job.id}")])
    body = ui.heading("💬 زیرنویس") + ui.paragraph("زبان‌های واقعی موجود در metadata ویدیو:")
    body += ui.table([(x.language, ", ".join(x.formats)) for x in metadata.subtitles[:8]], headers=("زبان", "فرمت‌ها"), compact=True)
    return Screen(body=body, rows=rows)


def clip_time_screen(job: Job, stage: str, start: float | None = None) -> Screen:
    if stage == "start":
        text = "زمان شروع را به شکل 00:01:20 یا 80 ثانیه بفرست."
    elif stage == "end":
        text = f"زمان شروع {duration_text(int(start or 0))} ثبت شد. زمان پایان را بفرست."
    else:
        text = f"بازه {duration_text(int((job.clip_range or [0, 0])[0]))} تا {duration_text(int((job.clip_range or [0, 0])[1]))} ثبت شد."
    rows = []
    if stage == "confirm" and job.clip_range:
        rows.append([button("✅ تایید و دانلود", f"clip:confirm:{job.id}", "success")])
        rows.append([button("✏️ تغییر زمان", f"clip:edit:{job.id}")])
    rows.append([button("❌ لغو", f"clip:cancel:{job.id}", "danger"), button("🔙 بازگشت", f"quality:{job.id}")])
    return Screen(body=ui.heading("✂️ برش ویدیو") + ui.paragraph(text), rows=rows)


def status_screen(job: Job, metadata: VideoMetadata | None = None, progress: dict[str, Any] | None = None) -> Screen:
    labels = {
        "probing": "🔍 در حال بررسی لینک",
        "queued": "⏳ در انتظار نوبت",
        "downloading": "📥 در حال دانلود ویدیو",
        "uploading": "📤 در حال ارسال به تلگرام",
        "cancelled": "🚫 دانلود لغو شد",
        "error": "⚠️ دانلود ناموفق بود",
    }
    title = (metadata.title if metadata else "ویدیو") or "ویدیو"
    rows: list[tuple[str, str]] = [("🎬 عنوان", title)]
    if metadata:
        rows.extend([
            ("🌐 منبع", metadata.extractor),
            ("🎥 کیفیت", str((job.selected or {}).get("label") or "در حال انتخاب")),
        ])
    body = ui.heading(labels.get(job.status, "📥 SilentDL")) + ui.table(rows, headers=("", ""), bordered=False, compact=True)
    if progress:
        body += RichProgressBuilder.build(progress.get("downloaded"), progress.get("total"), speed=progress.get("speed"), eta=progress.get("eta"))
    elif job.status in {"queued", "probing"}:
        body += ui.paragraph("مراحل پردازش در حال انجام است؛ درصد غیرواقعی نمایش داده نمی‌شود.")
    rows_buttons = [[button("❌ توقف دانلود", f"cancel:{job.id}", "danger")]] if job.status not in {"cancelled", "done", "error"} else []
    rows_buttons.append([button("🏠 خانه", "nav:home")])
    return Screen(body=body, rows=rows_buttons)


def result_screen(job: Job, result: DownloadResult, metadata: VideoMetadata | None, cleaned: bool) -> Screen:
    rows = [
        ("🎬 عنوان", result.title),
        ("🌐 منبع", result.extractor),
        ("🎥 کیفیت", result.quality),
        ("📦 حجم", size_text(result.size_bytes)),
        ("⏱ مدت", duration_text(result.duration)),
        ("🎥 ابعاد", f"{result.width}×{result.height}" if result.width and result.height else ""),
    ]
    body = ui.heading("✅ دانلود با موفقیت انجام شد!") + ui.table([(a, b) for a, b in rows if b], headers=("", ""), bordered=False, compact=True)
    body += ui.paragraph("✅ فایل موقت از سرور پاک شد" if cleaned else "⚠️ پاک‌سازی کامل نشد؛ پوشه موقت در پاک‌سازی بعدی بررسی می‌شود.")
    actions = [button("🔄 دانلود کیفیت دیگر", f"quality:{job.id}", "primary"), button("📥 دانلود جدید", "nav:new")]
    if metadata and any(x.kind == "audio" for x in metadata.formats):
        actions.append(button("🎧 دریافت صدا", f"audio:{job.id}"))
    if metadata and metadata.thumbnail_url:
        actions.append(button("🖼 دریافت کاور", f"cover:{job.id}"))
    rows_buttons = [actions[:2], actions[2:]] if len(actions) > 2 else [actions]
    rows_buttons.append([button("🏠 خانه", "nav:home")])
    return Screen(body=body, rows=[x for x in rows_buttons if x])


def error_screen(job: Job | None, message: str) -> Screen:
    actions: list[Button] = []
    if job is not None:
        actions.append(button("🔄 تلاش مجدد", f"retry:{job.id}", "primary"))
    actions.extend([button("📥 لینک جدید", "nav:new"), button("🏠 خانه", "nav:home")])
    return Screen(body=ui.heading("⚠️ دریافت ویدیو امکان‌پذیر نبود") + ui.paragraph(message), rows=_rows(actions[:1], actions[1:3], actions[3:4]))


def admin_screen(stats: dict[str, Any], *, maintenance: bool = False) -> Screen:
    rows = [
        ("👥 کل کاربران", stats.get("users", 0)),
        ("🟢 فعال امروز", stats.get("active_today", 0)),
        ("📥 دانلود امروز", stats.get("downloads_today", 0)),
        ("📦 حجم امروز", size_text(int(stats.get("bytes_today") or 0))),
        ("⚡ دانلود فعال", stats.get("active_jobs", 0)),
        ("⏳ در انتظار کیفیت", stats.get("waiting_jobs", 0)),
        ("💎 کاربران ویژه", stats.get("vip_users", 0)),
        ("❌ دانلود ناموفق", stats.get("failed", 0)),
        ("💾 فضای آزاد", f"{stats['disk_free_gb']:.1f} GB" if stats.get("disk_free_gb") is not None else "در دسترس نیست"),
        ("🧠 مصرف RAM", f"{stats['ram_used_mb']:.0f} / {stats['ram_total_mb']:.0f} MB" if stats.get("ram_total_mb") else "در دسترس نیست"),
        ("🔥 بار CPU", f"{stats['cpu_load']:.2f}" if stats.get("cpu_load") is not None else "در دسترس نیست"),
        ("🔧 حالت تعمیرات", "فعال" if maintenance else "غیرفعال"),
    ]
    body = ui.heading("🛡 SilentDL Administration") + ui.table(rows, headers=("آمار", "مقدار"), striped=True)
    rows_buttons = _rows(
        [button("👥 کاربران", "admin:users"), button("🗄 پاک‌سازی موقت", "admin:cleanup", "danger"), button("🗄 Cache", "admin:cache", "danger")],
        [button("📋 گزارش خطاها", "admin:errors"), button("🔧 yt-dlp", "admin:version")],
        [button("🔒 " + ("خروج از تعمیرات" if maintenance else "ورود به تعمیرات"), "admin:maintenance", "danger")],
        [button("🏠 خانه", "nav:home")],
    )
    return Screen(body=body, rows=rows_buttons)


def admin_users_screen(users: Sequence[dict[str, Any]]) -> Screen:
    rows: list[list[Button]] = []
    table_rows: list[tuple[str, str, str]] = []
    for user in users:
        user_id = int(user["user_id"])
        banned = bool(user.get("banned"))
        table_rows.append((str(user_id), user.get("username") or user.get("first_name") or "—", "مسدود" if banned else "فعال"))
        if banned:
            rows.append([button(f"✅ رفع مسدودی {user_id}", f"admin:unban:{user_id}", "success")])
        else:
            rows.append([button(f"🚫 مسدودسازی {user_id}", f"admin:confirm_ban:{user_id}", "danger")])
    body = ui.heading("👥 مدیریت کاربران") + ui.table(table_rows, headers=("ID", "کاربر", "وضعیت"), compact=True)
    rows.append([button("🔙 پنل مدیریت", "admin:home")])
    return Screen(body=body, rows=rows)


def admin_errors_screen(errors: Sequence[dict[str, Any]]) -> Screen:
    rows = [(str(x.get("id")), str(x.get("message") or "")[:100]) for x in errors]
    body = ui.heading("📋 گزارش خطاها") + (ui.table(rows, headers=("ID", "پیام"), compact=True) if rows else ui.paragraph("خطایی ثبت نشده است."))
    return Screen(body=body, rows=_rows([button("🔙 پنل مدیریت", "admin:home")]))
