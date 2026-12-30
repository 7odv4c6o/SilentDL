# SilentDL

**One Link. Unlimited Possibilities.**

SilentDL یک ربات تلگرام دانلود ویدیو با **فقط Python** است. حالت پیش‌فرض روی یک stack ساده UpPCoder اجرا می‌شود؛ حالت اختیاری دو سروری نیز دارد که UpPCoder ربات اصلی و Altare worker دانلود/آپلود است. برای اجرای اصلی به Aiogram، PostgreSQL، Redis یا Docker Compose نیازی نیست.

> **نکته مهم درباره دامنه تحویل:** این نسخه هسته قابل اجرا و تست‌شده است، نه ادعای پیاده‌سازی کامل همه ۲۶ بخش درخواست قبلی. قابلیت‌های خارج از این Python-only stack و مواردی که به توکن/سرویس زنده نیاز دارند، در بخش «محدودیت‌های صادقانه» ذکر شده‌اند. هیچ دکمه‌ای برای قابلیت ناتمام قرار داده نشده است.

---

## قابلیت‌های پیاده‌سازی‌شده

- Python 3.12+ و معماری کاملاً asynchronous با `asyncio` و `httpx`.
- Long polling واقعی Telegram Bot API و health endpoint روی `0.0.0.0:$PORT`.
- **Telegram Rich Messages** با `sendRichMessage` و `rich_message.html` به صورت JSON.
- ویرایش همان پیام با `editMessageText` و `rich_message`.
- Rich HTML: heading، paragraph، table، details، blockquote، footer، divider و media block.
- Embedded buttons با `<tg-button-row>` و `<tg-button>` و رنگ واقعی تلگرام: `primary` آبی، `success` سبز و `danger` قرمز؛ دکمه‌های بدون انتخاب، آبی پیش‌فرض می‌گیرند.
- استایل `link` فقط برای Rich Message است؛ در fallback کلاسیک به `primary` تبدیل می‌شود تا دکمه رنگی و معتبر بماند.
- Fallback واقعی برای نسخه‌های قدیمی: classic HTML + `InlineKeyboardMarkup`، نه حذف دکمه‌ها. رنگ `style` به Bot API 9.4 یا جدیدتر نیاز دارد.
- رابط فارسی RTL، مینیمال و مناسب موبایل؛ بدون تبلیغ، واترمارک یا Developed By.
- سازنده‌های مستقل: `RichMessageBuilder`، `RichButtonBuilder`، `RichTableBuilder`، `RichProgressBuilder`، `RichMediaBuilder` و `RichMessageRenderer`.
- Escape کردن تمام metadata و متن‌های دریافتی از سایت‌ها.
- دانلود با **yt-dlp** از extractorهای موجود و Generic Extractor؛ پشتیبانی قطعی از همه سایت‌ها ادعا نمی‌شود.
- Probe واقعی metadata: عنوان، منبع، منتشرکننده، مدت، ابعاد، تاریخ، بازدید/لایک، توضیحات، فرمت‌ها و زیرنویس‌های موجود.
- نمایش فقط فرمت‌های واقعی؛ ادغام کیفیت‌های تکراری، صفحه‌بندی، برچسب FPS/HDR و کیفیت عمودی در صورت وجود metadata.
- حجم دقیق یا تقریبی با `≈`؛ اگر حجم نامشخص باشد، مقدار ساختگی نمایش داده نمی‌شود.
- ترکیب ویدیو و صدای جدا با FFmpeg در صورت موجود بودن و سازگاری؛ در غیر این صورت فرمت سازگار/ Matroska بدون transcode پنهان.
- پیشرفت واقعی از `progress_hooks` با throttle؛ درصد غیرواقعی برای total_bytes نامشخص نمایش داده نمی‌شود.
- لغو دانلود و FFmpeg، حذف فایل‌های ناقص و پاک‌سازی پوشه موقت بعد از ارسال/خطا/لغو.
- ارسال با `sendVideo` و `supports_streaming=true`؛ fallback واقعی به `sendDocument` در رد شدن codec/container.
- ارسال کاور واقعی، دریافت زیرنویس SRT/VTT و استخراج صدا با FFmpeg.
- فرمت‌های صوتی ارائه‌شده: Original، MP3 (320/256/192/128)، M4A، AAC، OPUS، WAV و FLAC؛ موفقیت هر تبدیل به codecهای FFmpeg سرور بستگی دارد.
- برش ویدیو با FFmpeg و اعتبارسنجی بازه زمانی.
- دریافت چند لینک تا سقف `MAX_DOWNLOADS_PER_USER` و انتخاب یک آیتم از playlist ساده (حداکثر ۱۰۰ آیتم در probe).
- Cache واقعی Telegram `file_id` برای محتوای public، کلید شامل bot/extractor/video/کیفیت/processing/delivery و حذف cache در صورت file_id نامعتبر.
- SQLite با migration SQL واقعی، indexes، تراکنش atomic برای مصرف روزانه و تاریخچه؛ فقط روی سرور اصلی.
- حالت اختیاری UpPCoder + Altare با HTTP احراز هویت‌شده: UpPCoder job را dispatch می‌کند، Altare دانلود و آپلود مستقیم تلگرام را انجام می‌دهد و نتیجه را به API اصلی برمی‌گرداند.
- صف `asyncio`، workerهای جدا، محدودیت همزمانی سراسری و هر کاربر، recovery ایمن پس از restart.
- پنل `/admin` برای آمار واقعی SQLite، مدیریت کاربران، ban/unban با تایید، پاک‌سازی موقت، Cache، گزارش خطا، نسخه yt-dlp و maintenance mode.
- اعتبارسنجی URL، DNS، redirectهای metadata، مسدودسازی IP/private/localhost/metadata endpoint، validation callback ownership/expiry و عدم استفاده از `shell=True`.

---

## ساختار پروژه

```text
SilentDL/
├── app/
│   ├── main.py             # python -m app.main
│   ├── entrypoint.py       # انتخاب main یا worker از BOT_MODE
│   ├── bot.py              # polling، state machine، queue و callbacks
│   ├── worker.py           # Altare HTTP download/upload worker
│   ├── worker_common.py    # authenticated worker HTTP protocol
│   ├── config.py           # environment settings
│   ├── database.py         # async wrappers around SQLite
│   ├── downloader.py       # yt-dlp + FFmpeg engine
│   ├── models.py           # domain models
│   ├── rich_ui.py          # Rich builders + classic fallback
│   ├── screens.py          # فارسی RTL screens
│   ├── security.py         # URL/DNS/path/error safety
│   └── telegram.py         # HTTPX Bot API client
├── migrations/001_initial.sql
├── tests/
├── requirements.txt
├── .env.example
├── run.py                  # python run.py
└── README.md
```

---

## نصب و اجرا روی UpPCoder

### ۱. ساخت stack

در UpPCoder هنگام ساخت stack، گزینه زبان/runtime را **Python** انتخاب کنید؛ Node.js، Docker Compose، PostgreSQL یا Redis لازم نیست. اگر قالب از قبل ساخته‌شده انتخاب می‌کنید، قالب **Python** را انتخاب کنید. برنامه یک health server داخلی دارد و نیازی به FastAPI یا Flask نیست.

### ۲. آپلود فایل‌ها روی GitHub و UpPCoder

برای GitHub، ZIP را extract کنید و پوشه `SilentDL` را در repository قرار دهید؛ لازم نیست خود ZIP را commit کنید. فایل `.env` و توکن را commit نکنید.

سپس در UpPCoder repository GitHub را به stack وصل کنید یا فایل `SilentDL.zip` را آپلود و extract کنید. مسیر working directory باید `SilentDL` باشد.

### ۳. نصب وابستگی‌ها

در app UpPCoder که `pixi.toml` ساخت platform دارد، از working directory پروژه اجرا کن:

```bash
pixi add -e python-dev --pypi \
  "httpx[socks]>=0.27,<1" \
  "yt-dlp[default]>=2026.12.12" "deno>=2.6,<3" \
  "python-dotenv>=1.0,<2" \
  "imageio-ffmpeg>=0.5,<1"
pixi run -e python-dev python -c "import httpx, yt_dlp, dotenv, imageio_ffmpeg; print('dependencies OK')"
```

`imageio-ffmpeg` یک باینری FFmpeg برای محیط‌هایی که FFmpeg سیستم ندارند فراهم می‌کند. برای metadata دقیق‌تر، `ffprobe` را نیز روی Ubuntu نصب کنید. اگر project خودت `pixi.toml` دارد، آن را روی manifest ساخت platform بازنویسی نکن؛ طبق راهنمای Pixi، project را در فولدر جدا clone/install کن.

### ۴. متغیرهای محیطی

حداقل موارد زیر را تنظیم کنید:

```env
BOT_TOKEN=<token from @BotFather>
ADMIN_IDS=<your numeric Telegram user ID>
MAX_FILE_SIZE_MB=45
MAX_CONCURRENT_DOWNLOADS=2
MAX_DOWNLOADS_PER_USER=1
TEMP_DIRECTORY=/tmp/silentdl
PORT=8000
```

برای محدود کردن کاربران دیگر، `ALLOWED_USER_IDS=123,456` را تنظیم کنید. اگر هیچ whitelistای تنظیم نشود، ربات در حالت open اجرا می‌شود که برای سرور عمومی توصیه نمی‌شود.

فایل `.env.example` تمام تنظیمات قابل استفاده این نسخه را دارد. توکن، cookie و اطلاعات حساس را در log commit نکنید.

### ۵. اجرا

اگر task با این نام وجود ندارد، برای تست foreground بساز و اجرا کن:

```bash
pixi task add -e python-dev silentdl "python run.py"
pixi run -e python-dev silentdl
```

برای auto-start، startup command platform را طبق تنظیمات UpPCoder به همین entry point وصل کن؛ taskهای `init` و `start` ساخت platform را کورکورانه overwrite نکن. health endpoint روی پورت `PORT` پاسخ `200 OK` و JSON status می‌دهد. بعد از اجرا `/start` را در تلگرام بفرست.

### ۶. به‌روزرسانی yt-dlp

به صورت دوره‌ای نسخه `yt-dlp` و `imageio-ffmpeg` را در `requirements.txt` و environment Pixi به‌روز کن، commit/deploy کن و process را restart کن.

---

## اجرا مستقیم روی Ubuntu

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv ffmpeg
cd SilentDL
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# .env را با BOT_TOKEN و ADMIN_IDS پر کنید
python run.py
```

SQLite و migration هنگام اولین اجرا ساخته می‌شوند؛ نیازی به ساخت دیتابیس جداگانه نیست.

---

## Local Telegram Bot API Server (اختیاری)

کلاینت از `LOCAL_BOT_API_URL` پشتیبانی می‌کند، اما **خود Local Bot API Server در این ZIP Python-only گنجانده نشده است**. برای استفاده، آن server را جداگانه و مطابق مستندات رسمی تلگرام راه‌اندازی کنید، سپس:

```env
USE_LOCAL_BOT_API=true
LOCAL_BOT_API_URL=http://127.0.0.1:8081
MAX_FILE_SIZE_MB=2000
```

در حالت Cloud سقف آپلود ۵۰ MB و مقدار امن پیش‌فرض ۴۵ MB اعمال می‌شود. `TELEGRAM_API_ID` و `TELEGRAM_API_HASH` برای long polling با bot token لازم نیستند؛ آنها برای MTProto client کاربرد دارند. shared volume فقط زمانی لازم است که خود Local Bot API Server برای ذخیره فایل به آن وابسته باشد؛ client این ربات فایل را مستقیماً از طریق HTTP به آن server ارسال می‌کند.

---

## دستورات و callbacks

| دستور | عملکرد |
|---|---|
| `/start` | صفحه اصلی Rich |
| `/help` | راهنما |
| `/quality` | تنظیمات کیفیت پیش‌فرض |
| `/status` | وضعیت دانلودهای فعال |
| `/cancel` | لغو همه دانلودهای فعال کاربر |
| `/profile` | حساب کاربری از SQLite |
| `/settings` | تنظیمات شخصی |
| `/history` | تاریخچه واقعی |
| `/sites` | فهرست extractorهای نصب‌شده yt-dlp |
| `/admin` | پنل مدیر، فقط `ADMIN_IDS` |

ارسال مستقیم لینک کافی است؛ دکمه «دانلود جدید» فقط راهنما است. callbackهای job با ID کوتاه تصادفی، ownership، chat binding و TTL بررسی می‌شوند.

---

## امنیت و حریم خصوصی

- فقط HTTP/HTTPS، بدون credentials در URL؛ localhost، IPهای خصوصی/loopback/link-local/metadata و دامنه‌های داخلی مسدود می‌شوند.
- DNS همه answerها بررسی می‌شود و redirectهای فایل‌های metadata مجدداً اعتبارسنجی می‌شوند.
- metadata و thumbnail/subtitle با streaming و سقف حجم دانلود می‌شوند، نه با بارگذاری نامحدود در RAM.
- تمام متن‌های پویا در Rich HTML escape می‌شوند؛ callback data حداکثر ۶۴ بایت است.
- token تلگرام، مقادیر `Bearer` و مقادیر حساس در logهای application و HTTPX با logging filter redact می‌شوند؛ URLهای امضاشده نیز sanitized می‌شوند.
- metadata زنده برای UI در حافظه است، اما URLهای signed/thumbnail/playlist در دیتابیس ذخیره نمی‌شوند. jobهای موقت پس از TTL پاک می‌شوند.
- Cache فقط برای metadata public و بدون محدودیت سنی/خصوصی انجام می‌شود؛ محتوای خصوصی بین کاربران share نمی‌شود.
- `shell=True` استفاده نمی‌شود و ورودی کاربر مستقیماً در command اجرا نمی‌شود.

> **محدودیت SSRF:** guard ابتدایی URL/DNS و metadata در کد است، اما requests داخلی extractor-specific، HLS/DASH و redirectهای داخل yt-dlp نیز وجود دارند. برای حفاظت کامل شبکه، worker باید با egress firewall/NetworkPolicy از شبکه داخلی و metadata service ایزوله باشد. بدون این ایزوله‌سازی شبکه، ادعای SSRF صددرصدی نمی‌شود.

- `ENABLE_ADULT_SOURCES=false` پیش‌فرض است. فعال کردن آن هیچ bypass age/login/payment/DRM/access control انجام نمی‌دهد؛ فقط محتوای عمومی و قانونی. cookieها حساس‌اند و نباید commit/log شوند.

---

## تست و وضعیت راستی‌آزمایی

```bash
pytest -q
```

در sandbox این پروژه **۲۸ تست موفق** دارد، شامل:

- Rich rendering، escaping، رنگ واقعی buttons و fallback keyboard.
- URL/security و timestamp validation.
- SQLite repository، settings، history، cache و atomic usage.
- callback ownership و flow کامل bot با API/downloader ساختگی.
- HTTPX JSON payload، fallback و 429 بدون retry کور.
- auth worker، dispatch remote، completion idempotent، لغو remote، آپلود مستقیم worker و cleanup.
- redaction token تلگرام و secrets در logهای HTTPX/application.
- startup smoke test برای entry point اصلی و جلوگیری از regressionهای import در `bot.main()`.
- integration محلی دو server با HTTP واقعی و Telegram/downloader ساختگی.
- **دانلود واقعی محلی MP4 با yt-dlp**، extraction metadata، MP3 با FFmpeg و clip با FFmpeg.

تست live Telegram Bot API و دانلود از سایت خارجی بدون `BOT_TOKEN` و شبکه کنترل‌شده انجام نشده و به عنوان موفق اعلام نمی‌شود. تست live باید بعد از تنظیم توکن و روی یک لینک عمومی مجاز انجام شود.

---

## محدودیت‌های صادقانه این نسخه Python-only

موارد زیر در این تحویل فعال نیستند یا کامل نیستند و برای آنها دکمه ساختگی قرار داده نشده است:

- Aiogram، PostgreSQL، SQLAlchemy 2 Async، Alembic، Redis، ARQ و Docker Compose؛ جایگزین این نسخه SQLite و `asyncio` است.
- Playwright/browser automation؛ در این stack فعال نشده است.
- فروش VIP با Telegram Stars، pre-checkout/refund کامل، force-join و English UI کامل.
- GIF، تبدیل فرمت ویدیو، compression و split خودکار ویدیو.
- دانلود خودکار کل playlist؛ فقط انتخاب آیتم از playlist ساده پشتیبانی می‌شود.
- چند replica اصلی polling یا distributed lock کامل بین چند main process؛ حالت عادی و حالت Altare هر دو یک main instance نیاز دارند. lease/heartbeat کامل برای کرش worker در این نسخه پیاده نشده است.
- راه‌اندازی خودکار Local Bot API Server؛ client از آن پشتیبانی می‌کند اما server جداگانه است.
- تضمین ۱۰۰٪ پشتیبانی همه سایت‌ها، دور زدن DRM/ورود/پرداخت/محدودیت سنی یا دسترسی.

برای فایل‌های بزرگ‌تر از ظرفیت Telegram، کیفیت پایین‌تر، ارسال به صورت document یا Local Bot API با محدودیت تنظیم‌شده قابل استفاده است؛ compression/split خودکار در این نسخه وجود ندارد.

---

## UpPCoder اصلی + Altare worker (اختیاری)

این حالت در همین ZIP پیاده شده است و همچنان **فقط Python** است. UpPCoder ربات اصلی، polling تلگرام و تنها مالک SQLite است؛ Altare worker دانلود/تبدیل و آپلود مستقیم تلگرام را انجام می‌دهد. فایل ویدیو بین دو سرور منتقل نمی‌شود.

> **الزام شبکه Altare:** برای این معماری push از **Altare App Hosting با Python و آدرس HTTPS عمومی** استفاده کنید. worker باید `POST /api/v1/download` را از UpPCoder دریافت کند. پلن Bot Hosting که فقط اتصال خروجی می‌دهد و public inbound URL ندارد، به‌تنهایی برای این endpoint کافی نیست.

### تنظیم UpPCoder (main)

```env
BOT_MODE=main
REMOTE_DOWNLOADS=true
BOT_TOKEN=<same Telegram bot token>
DOWNLOAD_WORKER_URL=https://your-altare-app.example
WORKER_API_TOKEN=<long random shared secret>
PORT=8000
```

`DOWNLOAD_WORKER_URL` آدرس base Altare است، نه آدرس کامل endpoint.

### ساخت Altare App Hosting (worker)

1. در Altare console، **Apps → New app → GitHub repository** را انتخاب کن و همین repository و branch را وصل کن.
2. **Root directory** را همان مسیری بگذار که `run.py` و `requirements.txt` در آن هستند.
3. runtime را **Python 3.12 یا 3.13** انتخاب کن. install command: `python -m pip install -r requirements.txt`، build command خالی، start command: `python run.py` و health check path: `/health`.
4. Altare مقدار `PORT` را به app می‌دهد. مقدار `8000` را روی Altare hard-code نکن؛ کد روی `0.0.0.0` و مقدار `PORT` گوش می‌دهد.

### تنظیم Altare (worker)

```env
BOT_MODE=worker
MAIN_API_URL=https://your-uppcoder-app.example
WORKER_API_TOKEN=<same long random shared secret>
BOT_TOKEN=<new Telegram bot token after rotation>
TEMP_DIRECTORY=/tmp/silentdl
MAX_CONCURRENT_DOWNLOADS=1
ENABLE_ADULT_SOURCES=false
# PORT is supplied by Altare; do not override it with 8000.
```

`MAIN_API_URL` آدرس base عمومی UpPCoder است، بدون query string و بدون `_gate_code`. بعد از deploy، health worker را بررسی کن:

```bash
curl -sS https://your-altare-app.example/health
# {"status":"ok","app":"SilentDL-worker"}
```

سپس روی UpPCoder `REMOTE_DOWNLOADS=true` و `DOWNLOAD_WORKER_URL` را به آدرس base HTTPS همین Altare app تنظیم و main را restart کن. هر دو طرف با `python run.py` اجرا می‌شوند؛ UpPCoder از environment Pixi و Altare از install command Python استفاده می‌کند. در production فقط HTTPS استفاده کنید؛ HTTP loopback فقط برای تست محلی مجاز است.

### جریان واقعی job

1. ابتدا Altare از مسیر احراز هویت شده `/api/v1/probe` کیفیت‌ها را بررسی می‌کند. سپس UpPCoder اطلاعات و درخواست را در SQLite ثبت می‌کند.
2. UpPCoder payload را با `Authorization: Bearer ...` به Altare می‌فرستد.
3. Altare با yt-dlp/FFmpeg دانلود و پردازش می‌کند و فایل را مستقیم با `sendVideo`/`sendDocument`/`sendAudio` به تلگرام آپلود می‌کند.
4. Altare فایل موقت خود را پاک می‌کند و فقط file_id و نتیجه کوچک را به `/api/v1/worker/complete` در UpPCoder گزارش می‌دهد.
5. UpPCoder history، usage، cache و وضعیت `done` را ثبت می‌کند. completion تکراری بعد از `done` نادیده گرفته می‌شود.
6. لغو توسط flag persisted در SQLite و endpoint بررسی job به worker اطلاع داده می‌شود.

### امنیت و محدودیت‌های این حالت

- توکن داخلی یک secret مشترک است؛ آن را در GitHub یا log commit/چاپ نکنید.
- SQLite و credentialهای دیتابیس روی Altare کپی نمی‌شوند. فقط یک instance اصلی polling تلگرام اجرا کنید.
- اگر Altare کرش کند یا نتیجه آپلود نامشخص باشد، retry خودکار برای جلوگیری از ارسال تکراری انجام نمی‌شود. پس از restart اصلی، jobs remote در حال دانلود/آپلود به خطای قابل بررسی تبدیل می‌شوند.
- اگر callbackهای complete برای چند بار ناموفق بمانند، recovery دستی لازم است؛ این نسخه lease/heartbeat کامل distributed ندارد.
- اتصال دو سرور و آپلود زنده تلگرام هنوز در sandbox آزمایش نشده است؛ integration محلی با HTTP واقعی و API/downloader ساختگی انجام شده است.

---

## منابع و منابع مصرفی UpPCoder

پلن‌های رایگان UpPCoder منابع CPU/RAM/دیسک/زمان محدودی دارند. برای پایداری:

- `MAX_CONCURRENT_DOWNLOADS=1` یا `2` نگه دارید.
- در Cloud `MAX_FILE_SIZE_MB=45` و در Local API فقط در صورت نیاز مقدار بزرگ‌تر تنظیم کنید.
- دانلودهای حجیم، transcode و چند worker هم‌زمان می‌توانند سهمیه CPU/دیسک را سریع مصرف کنند.
- فایل‌های موقت پس از ارسال/خطا/لغو حذف می‌شوند و startup نیز پوشه‌های قدیمی را پاک‌سازی می‌کند.
