"""Rich Message builders and a classic Telegram HTML/InlineKeyboard fallback.

Only tags documented for Rich HTML are emitted.  Dynamic values are escaped at
the builder boundary; callers should not interpolate untrusted text themselves.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Iterable, Sequence


class RichUIError(ValueError):
    pass


# Bot API 9.4+ button colors.  Rich messages also support the rich-only
# ``link`` style; classic InlineKeyboardMarkup does not, so that style is
# rendered as a normal blue primary button in the fallback.
DEFAULT_BUTTON_STYLE = "primary"
CLASSIC_BUTTON_STYLES = {"primary", "success", "danger"}


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


@dataclass(frozen=True)
class Button:
    label: str
    callback_data: str | None = None
    url: str | None = None
    style: str | None = None

    def __post_init__(self) -> None:
        if not self.label or len(self.label) > 100:
            raise RichUIError("Button label must be 1–100 characters")
        if bool(self.callback_data) == bool(self.url):
            raise RichUIError("Exactly one of callback_data and url is required")
        if self.callback_data is not None:
            if not self.callback_data or len(self.callback_data.encode("utf-8")) > 64:
                raise RichUIError("callback_data must be 1–64 UTF-8 bytes")
        if self.url is not None and not self.url.startswith(("https://", "http://", "tg://")):
            raise RichUIError("Button URL must use HTTP, HTTPS, or tg://")
        if self.style is not None and self.style not in {"primary", "success", "danger", "link"}:
            raise RichUIError("Unsupported button style")
        if self.style == "link" and self.callback_data is None:
            raise RichUIError("link style is only valid for callback buttons")


@dataclass
class MediaBinding:
    media_id: str
    media_type: str
    media: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.media_id):
            raise RichUIError("Invalid media id")
        if self.media_type not in {"photo", "video", "document", "audio"}:
            raise RichUIError("Invalid media type")
        if not self.media:
            raise RichUIError("Media source is required")

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.media_id, "media": {"type": self.media_type, "media": self.media}}


@dataclass
class Screen:
    body: str
    rows: list[list[Button]] = field(default_factory=list)
    media: list[MediaBinding] = field(default_factory=list)
    is_rtl: bool = True


@dataclass
class RenderedMessage:
    html: str
    classic_text: str
    reply_markup: dict[str, Any] | None
    rich_message: dict[str, Any]


class RichButtonBuilder:
    @staticmethod
    def button(
        label: str,
        *,
        callback_data: str | None = None,
        url: str | None = None,
        style: str | None = None,
    ) -> Button:
        return Button(label, callback_data=callback_data, url=url, style=style)

    @staticmethod
    def row(*buttons: Button, align: str = "center") -> list[Button]:
        if not 1 <= len(buttons) <= 8:
            raise RichUIError("A rich button row needs 1–8 buttons")
        if align not in {"left", "center", "right"}:
            raise RichUIError("Invalid button alignment")
        return list(buttons)

    @staticmethod
    def html(button: Button) -> str:
        attrs = [f'type="{"callback_data" if button.callback_data else "url"}"']
        if button.callback_data is not None:
            attrs.append(f'data="{esc(button.callback_data)}"')
        else:
            attrs.append(f'url="{esc(button.url)}"')
        # Every rendered button gets a real Telegram color.  Callers may
        # override it with success/danger/link; None means the main-action blue.
        style = button.style or DEFAULT_BUTTON_STYLE
        attrs.append(f'style="{esc(style)}"')
        return f'<tg-button {" ".join(attrs)}>{esc(button.label)}</tg-button>'

    @classmethod
    def rows_html(cls, rows: Sequence[Sequence[Button]]) -> str:
        result: list[str] = []
        for row in rows:
            if not 1 <= len(row) <= 8:
                raise RichUIError("A rich button row needs 1–8 buttons")
            result.append('<tg-button-row align="center">' + "".join(cls.html(x) for x in row) + "</tg-button-row>")
        return "".join(result)

    @staticmethod
    def keyboard(rows: Sequence[Sequence[Button]]) -> dict[str, Any] | None:
        keyboard: list[list[dict[str, Any]]] = []
        for row in rows:
            line: list[dict[str, Any]] = []
            for button in row:
                item: dict[str, Any] = {"text": button.label}
                if button.callback_data is not None:
                    item["callback_data"] = button.callback_data
                else:
                    item["url"] = button.url
                # InlineKeyboardButton supports primary/success/danger since
                # Bot API 9.4.  The rich-only link style has no classic
                # equivalent, so use the valid blue fallback instead of
                # sending an unsupported style value to Telegram.
                style = button.style or DEFAULT_BUTTON_STYLE
                item["style"] = style if style in CLASSIC_BUTTON_STYLES else DEFAULT_BUTTON_STYLE
                line.append(item)
            keyboard.append(line)
        return {"inline_keyboard": keyboard} if keyboard else None


class RichTableBuilder:
    @staticmethod
    def build(
        rows: Iterable[Sequence[Any]],
        *,
        headers: Sequence[Any] | None = None,
        bordered: bool = True,
        striped: bool = False,
        compact: bool = False,
        caption: str | None = None,
    ) -> str:
        attrs = []
        if bordered:
            attrs.append("bordered")
        if striped:
            attrs.append("striped")
        if compact:
            attrs.append("compact")
        opening = f'<table {" ".join(attrs)}>' if attrs else "<table>"
        if caption:
            opening += f"<caption>{esc(caption)}</caption>"
        body: list[str] = []
        if headers:
            body.append("<tr>" + "".join(f'<th align="left">{esc(x)}</th>' for x in headers) + "</tr>")
        for row in rows:
            if len(row) > 20:
                raise RichUIError("A rich table cannot have more than 20 columns")
            body.append("<tr>" + "".join(f'<td align="left">{esc(x)}</td>' for x in row) + "</tr>")
        return opening + "".join(body) + "</table>"


class RichProgressBuilder:
    @staticmethod
    def build(downloaded: int | None, total: int | None, *, speed: float | None = None, eta: float | None = None) -> str:
        if not total or total <= 0 or downloaded is None:
            detail = "پیشرفت قابل محاسبه نیست؛ دریافت ادامه دارد"
            if speed and speed > 0:
                detail += f" • سرعت ≈ {speed / 1048576:.1f} MB/s"
            return f"<p>⏳ {esc(detail)}</p>"
        percent = max(0, min(100, downloaded * 100 / total))
        filled = round(percent / 10) * 2
        bar = "█" * filled + "░" * (20 - filled)
        speed_text = f" • 🚀 {speed / 1048576:.1f} MB/s" if speed and speed > 0 else ""
        eta_text = f" • ⏳ {max(0, round(eta))} ثانیه" if eta is not None and eta >= 0 else ""
        return (
            f"<p><code>{bar}</code> <b>{percent:.0f}%</b></p>"
            f"<p>📦 {downloaded / 1048576:.1f} / {total / 1048576:.1f} MB"
            f"{speed_text}{eta_text}</p>"
        )


class RichMediaBuilder:
    @staticmethod
    def photo(source: str, *, media_id: str = "cover", caption: str = "") -> tuple[str, MediaBinding | None]:
        """Return an own-block photo and an optional file_id/URL binding.

        HTTP(S) sources are direct Rich media.  Telegram file_id values use a
        tg:// reference plus an InputRichMessageMedia binding.
        """
        if source.startswith(("https://", "http://")):
            cap = f"<figcaption>{esc(caption)}</figcaption>" if caption else ""
            return f'<tg-collage><figure><img src="{esc(source)}"/>{cap}</figure></tg-collage>', None
        binding = MediaBinding(media_id, "photo", source)
        cap = f"<figcaption>{esc(caption)}</figcaption>" if caption else ""
        return (
            f'<tg-collage><figure><img src="tg://photo?id={esc(media_id)}"/>{cap}</figure></tg-collage>',
            binding,
        )

    @staticmethod
    def video(source: str, *, media_id: str = "video", caption: str = "") -> tuple[str, MediaBinding]:
        binding = MediaBinding(media_id, "video", source)
        cap = f"<figcaption>{esc(caption)}</figcaption>" if caption else ""
        return (
            f'<tg-collage><figure><img src="tg://video?id={esc(media_id)}"/>{cap}</figure></tg-collage>',
            binding,
        )


class RichMessageBuilder:
    heading = staticmethod(lambda text, level=2: f"<h{min(6, max(1, level))}>{esc(text)}</h{min(6, max(1, level))}>")
    paragraph = staticmethod(lambda text: f"<p>{esc(text)}</p>")
    divider = staticmethod(lambda: "<hr/>")
    footer = staticmethod(lambda text: f"<footer>{esc(text)}</footer>")
    details = staticmethod(lambda summary, body, open_=False: f"<details{' open' if open_ else ''}><summary>{esc(summary)}</summary>{body}</details>")
    quote = staticmethod(lambda text: f"<blockquote><p>{esc(text)}</p></blockquote>")
    table = RichTableBuilder.build
    progress = RichProgressBuilder.build


class _ClassicParser(HTMLParser):
    _inline = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "blockquote", "tg-spoiler", "span"}
    _blocks = {"p", "div", "tr", "li", "ul", "ol", "table", "details", "summary", "footer", "hr", "tg-collage", "figure"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"tg-button", "tg-button-row"}:
            self.skip += 1
            return
        if self.skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.parts.append("<b>")
        elif tag in self._inline:
            if tag == "a":
                href = dict(attrs).get("href") or ""
                self.parts.append(f'<a href="{html.escape(href, quote=True)}">')
            elif tag == "span":
                self.parts.append("<tg-spoiler>")
            else:
                self.parts.append(f"<{tag}>")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "img":
            self.parts.append(" [تصویر] ")
        elif tag in self._blocks:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"hr", "br", "img"}:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"tg-button", "tg-button-row"}:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.parts.append("</b>\n")
        elif tag in self._inline:
            if tag == "span":
                self.parts.append("</tg-spoiler>")
            else:
                self.parts.append(f"</{tag}>")
        elif tag in self._blocks or tag in {"td", "th"}:
            self.parts.append("\n" if tag not in {"td", "th"} else "")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if not self.skip:
            self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if not self.skip:
            self.parts.append(f"&#{name};")


def rich_to_classic(source: str) -> str:
    parser = _ClassicParser()
    parser.feed(source)
    parser.close()
    text = "".join(parser.parts)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = text.strip()
    if len(text) > 4000:
        text = text[:3900] + "…"
    return text or "پیام"


class RichMessageRenderer:
    @staticmethod
    def render(screen: Screen) -> RenderedMessage:
        rich_html = screen.body + RichButtonBuilder.rows_html(screen.rows)
        if len(rich_html.encode("utf-8")) > 32768:
            raise RichUIError("Rich message exceeds the 32768-byte limit")
        rich_message: dict[str, Any] = {"html": rich_html, "is_rtl": screen.is_rtl}
        if screen.media:
            rich_message["media"] = [x.as_dict() for x in screen.media]
        return RenderedMessage(
            html=rich_html,
            classic_text=rich_to_classic(rich_html),
            reply_markup=RichButtonBuilder.keyboard(screen.rows),
            rich_message=rich_message,
        )


# Convenience constructors used by the bot screens.
def button(label: str, data: str, style: str | None = None) -> Button:
    return Button(label, callback_data=data, style=style)


def url_button(label: str, url: str) -> Button:
    return Button(label, url=url)


def rows(*groups: Sequence[Button]) -> list[list[Button]]:
    return [list(group) for group in groups if group]
