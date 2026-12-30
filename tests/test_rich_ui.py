from __future__ import annotations

import pytest

from app.rich_ui import (
    Button,
    RichButtonBuilder,
    RichMessageRenderer,
    RichProgressBuilder,
    RichTableBuilder,
    Screen,
    esc,
)


def test_dynamic_values_are_escaped_and_buttons_have_real_keyboard() -> None:
    screen = Screen(
        body="<h2>" + esc("<script>alert('x')</script>") + "</h2>",
        rows=[[Button("بازگشت", callback_data="nav:home"), Button("حذف", callback_data="del:1", style="danger")]],
    )
    rendered = RichMessageRenderer.render(screen)
    assert "&lt;script&gt;" in rendered.html
    assert '<tg-button type="callback_data" data="nav:home" style="primary">' in rendered.html
    assert 'style="danger"' in rendered.html
    assert rendered.reply_markup["inline_keyboard"][0][0]["style"] == "primary"
    assert rendered.reply_markup["inline_keyboard"][0][1]["style"] == "danger"
    assert "tg-button" not in rendered.classic_text
    assert "inline_keyboard" in str(rendered.reply_markup)


def test_callback_data_limit_and_style_rules() -> None:
    with pytest.raises(ValueError):
        Button("x", callback_data="x" * 65)
    with pytest.raises(ValueError):
        Button("x", url="https://example.com", style="link")
    with pytest.raises(ValueError):
        Button("x", callback_data="a", url="https://example.com")


def test_table_and_progress_do_not_invent_values() -> None:
    table = RichTableBuilder.build([["<b>unsafe</b>", 2]])
    assert "&lt;b&gt;" in table
    unknown = RichProgressBuilder.build(10, None)
    assert "100%" not in unknown and "60%" not in unknown
    known = RichProgressBuilder.build(50, 100)
    assert "50%" in known


def test_button_row_limit() -> None:
    with pytest.raises(ValueError):
        RichButtonBuilder.row(*[Button(str(i), callback_data=str(i)) for i in range(9)])


def test_all_buttons_have_real_classic_colors_and_rich_styles() -> None:
    rows = [[
        Button("آبی", callback_data="blue"),
        Button("سبز", callback_data="green", style="success"),
        Button("قرمز", callback_data="red", style="danger"),
        Button("لینک ریچ", callback_data="link", style="link"),
    ]]
    rendered = RichMessageRenderer.render(Screen("<p>test</p>", rows=rows))
    assert 'style="primary"' in rendered.html
    assert 'style="success"' in rendered.html
    assert 'style="danger"' in rendered.html
    assert 'style="link"' in rendered.html
    # link is rich-only; the classic fallback must not send that invalid value.
    assert [x["style"] for x in rendered.reply_markup["inline_keyboard"][0]] == [
        "primary", "success", "danger", "primary",
    ]
