"""Retries of scripts/fetch_mushaf_fonts.py against a throttling host (no network)."""

from __future__ import annotations

import email.message
import io
import urllib.error
from pathlib import Path

import pytest

from scripts import fetch_mushaf_fonts as fonts

FONT = b"w" * (fonts.MIN_BYTES + 10)


def _http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.test/f", code, "busy", headers, io.BytesIO(b""))


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen(outcomes: list):
    calls = {"n": 0}

    def urlopen(_req, timeout=30):
        outcome = outcomes[min(calls["n"], len(outcomes) - 1)]
        calls["n"] += 1
        if isinstance(outcome, Exception):
            raise outcome
        return _Response(outcome)

    return urlopen, calls


def test_retries_throttled_503_then_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    urlopen, calls = _fake_urlopen([_http_error(503), _http_error(503, "3"), FONT])
    monkeypatch.setattr(fonts.urllib.request, "urlopen", urlopen)
    waits: list[float] = []
    dest = tmp_path / "p1.woff2"

    assert fonts._download_one("https://example.test", "QCF_P001.woff2", dest, sleep=waits.append) == len(FONT)
    assert dest.read_bytes() == FONT
    assert calls["n"] == 3
    assert len(waits) == 2 and waits[0] > 0 and waits[1] == 3.0  # backoff, then the server's Retry-After


def test_gives_up_after_all_attempts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    urlopen, calls = _fake_urlopen([_http_error(503)])
    monkeypatch.setattr(fonts.urllib.request, "urlopen", urlopen)
    waits: list[float] = []

    with pytest.raises(RuntimeError, match="failed to fetch"):
        fonts._download_one("https://example.test", "QCF_P001.woff2", tmp_path / "p1.woff2", attempts=4, sleep=waits.append)
    assert calls["n"] == 4
    assert len(waits) == 3  # no wait after the last attempt


def test_not_found_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    urlopen, calls = _fake_urlopen([_http_error(404)])
    monkeypatch.setattr(fonts.urllib.request, "urlopen", urlopen)
    waits: list[float] = []

    with pytest.raises(RuntimeError, match="404"):
        fonts._download_one("https://example.test", "QCF_P001.woff2", tmp_path / "p1.woff2", sleep=waits.append)
    assert calls["n"] == 1 and waits == []


def test_retry_delay_grows_and_is_capped() -> None:
    assert 1.5 <= fonts._retry_delay(1, None) <= 2.5
    assert 6.0 <= fonts._retry_delay(3, None) <= 10.0
    assert fonts._retry_delay(20, None) <= fonts.MAX_BACKOFF_SECONDS * 1.25
    assert fonts._retry_delay(1, "120") == fonts.MAX_BACKOFF_SECONDS
    assert 1.5 <= fonts._retry_delay(1, "soon") <= 2.5  # unparsable Retry-After falls back
