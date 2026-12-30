from __future__ import annotations

import pytest

from app.bot import parse_timestamp
from app.security import UnsafeURLError, safe_filename, url_syntax


def test_url_scheme_and_credentials_are_rejected() -> None:
    for value in ("ftp://example.com/a.mp4", "javascript:alert(1)", "https://user:pass@example.com/a"):
        with pytest.raises(UnsafeURLError):
            url_syntax(value)


def test_private_and_local_addresses_are_rejected_even_with_adult_flag() -> None:
    for value in ("http://127.0.0.1/a", "http://10.0.0.2/a", "http://localhost/a", "http://169.254.169.254/latest"):
        with pytest.raises(UnsafeURLError):
            url_syntax(value, allow_adult=True)


def test_adult_source_requires_explicit_opt_in() -> None:
    with pytest.raises(UnsafeURLError):
        url_syntax("https://www.pornhub.com/example")
    assert url_syntax("https://www.pornhub.com/example", allow_adult=True).startswith("https://")


def test_public_https_syntax_is_accepted() -> None:
    assert url_syntax("https://example.com/watch?v=abc") == "https://example.com/watch?v=abc"


def test_filename_cannot_traverse() -> None:
    name = safe_filename("../../etc/passwd")
    assert "/" not in name and ".." not in name


def test_timestamp_parser() -> None:
    assert parse_timestamp("00:01:20") == 80
    assert parse_timestamp("01:20") == 80
    assert parse_timestamp("80.5") == 80.5
    assert parse_timestamp("00:99:00") is None
    assert parse_timestamp("not a time") is None
