"""Tests for URL canonicalisation, hashing, blocklist, registered-domain extraction."""

from __future__ import annotations

from pathlib import Path

import pytest

from scraper.core import urls


class TestCanonicalize:
    def test_drops_fragment(self):
        result = urls.canonicalize_url("https://Example.com/Path#section")
        assert "#" not in result
        assert "example.com" in result

    def test_lowercases_host(self):
        result = urls.canonicalize_url("https://EXAMPLE.com/Path")
        assert "example.com" in result
        # path casing is generally preserved
        assert "Path" in result or "path" in result

    def test_strips_common_tracking_params(self):
        result = urls.canonicalize_url("https://example.com/x?utm_source=foo&utm_medium=bar")
        assert "utm_source" not in result
        assert "utm_medium" not in result

    def test_keeps_meaningful_query(self):
        result = urls.canonicalize_url("https://example.com/x?id=42")
        assert "id=42" in result

    def test_handles_garbage_input(self):
        # courlan returns "" on garbage — canonicalize_url falls back
        result = urls.canonicalize_url("not-a-url")
        assert isinstance(result, str)


class TestUrlHash:
    def test_same_input_same_hash(self):
        assert urls.url_hash("https://a.b/c") == urls.url_hash("https://a.b/c")

    def test_different_input_different_hash(self):
        assert urls.url_hash("https://a.b/c") != urls.url_hash("https://a.b/d")

    def test_default_length(self):
        assert len(urls.url_hash("https://x")) == 16

    def test_custom_length(self):
        assert len(urls.url_hash("https://x", length=8)) == 8


class TestRegisteredDomain:
    def test_subdomain_collapsed(self):
        assert urls.registered_domain("https://blog.arxiv.org/abs/123") == "arxiv.org"

    def test_co_uk(self):
        assert urls.registered_domain("https://www.bbc.co.uk/news") == "bbc.co.uk"

    def test_bare_host(self):
        assert urls.registered_domain("https://example.com/x") == "example.com"


class TestBlocklist:
    def test_loads_and_matches(self, tmp_path: Path):
        bl = tmp_path / "block.txt"
        bl.write_text("twitter.com\n# comment\nfacebook.com\n", encoding="utf-8")
        urls._load_blocklist.cache_clear()

        assert urls.is_blocked("https://twitter.com/user", bl) is True
        assert urls.is_blocked("https://x.facebook.com/page", bl) is True
        assert urls.is_blocked("https://example.com/", bl) is False

    def test_missing_file_blocks_nothing(self, tmp_path: Path):
        urls._load_blocklist.cache_clear()
        bl = tmp_path / "no-such-file.txt"
        assert urls.is_blocked("https://twitter.com/", bl) is False

    def test_strips_comments_and_blanks(self, tmp_path: Path):
        bl = tmp_path / "b.txt"
        bl.write_text("# header\n\nfoo.com\n  bar.com  # trailing\n", encoding="utf-8")
        urls._load_blocklist.cache_clear()
        assert urls.is_blocked("https://foo.com/", bl) is True
        assert urls.is_blocked("https://bar.com/", bl) is True


class TestContentHash:
    def test_stable(self):
        assert urls.content_hash(b"hi") == urls.content_hash(b"hi")

    def test_different(self):
        assert urls.content_hash(b"hi") != urls.content_hash(b"bye")

    def test_full_sha256_length(self):
        assert len(urls.content_hash(b"x")) == 64
