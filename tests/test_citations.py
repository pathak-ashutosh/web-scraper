"""Citation generator tests: parsing, key generation, BibTeX, CSL-JSON, Hugo."""

from __future__ import annotations

import json

import pytest

from scraper.export.citations import (
    CitationItem,
    citation_from_page,
    make_citation_key,
    parse_authors,
    parse_date,
    to_bibtex,
    to_bibtex_collection,
    to_csl_dict,
    to_csl_json,
    to_hugo_frontmatter,
)
from scraper.storage.models import Page


class TestParseAuthors:
    def test_empty(self):
        assert parse_authors(None) == []
        assert parse_authors("") == []

    def test_single(self):
        assert parse_authors("Jane Doe") == ["Jane Doe"]

    def test_comma_separated(self):
        assert parse_authors("Jane Doe, John Smith") == ["Jane Doe", "John Smith"]

    def test_and_separated(self):
        assert parse_authors("Jane Doe and John Smith") == ["Jane Doe", "John Smith"]

    def test_arxiv_long_list(self):
        s = "Ashish Vaswani, Noam Shazeer, Niki Parmar"
        assert parse_authors(s) == ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar"]

    def test_strips_et_al(self):
        assert parse_authors("Jane Doe, et al.") == ["Jane Doe"]


class TestParseDate:
    def test_iso_datetime(self):
        y, iso = parse_date("2017-06-12T17:57:34+00:00")
        assert y == 2017
        assert iso == "2017-06-12"

    def test_plain_date(self):
        y, iso = parse_date("2008-05-13")
        assert y == 2008
        assert iso == "2008-05-13"

    def test_year_only(self):
        y, iso = parse_date("2020")
        assert y == 2020
        assert iso is None

    def test_year_month(self):
        y, iso = parse_date("2020-04")
        assert y == 2020
        assert iso is None

    def test_garbage(self):
        assert parse_date("nope") == (None, None)

    def test_none(self):
        assert parse_date(None) == (None, None)


class TestCitationKey:
    def test_author_year_word(self):
        k = make_citation_key(
            authors=["Ashish Vaswani"],
            year=2017,
            title="Attention Is All You Need",
            domain="arxiv.org",
            url_hash="abcd1234",
        )
        assert k == "vaswani2017attention"

    def test_no_author_uses_domain(self):
        k = make_citation_key(
            authors=[],
            year=2024,
            title="The Big News",
            domain="bbc.co.uk",
            url_hash="ffff0000",
        )
        assert k == "bbc2024big"

    def test_no_author_no_year_falls_back_to_hash(self):
        k = make_citation_key(
            authors=[],
            year=None,
            title=None,
            domain="example.com",
            url_hash="abcdef1234567890",
        )
        assert k == "example-abcdef12"

    def test_dropping_stopwords(self):
        k = make_citation_key(
            authors=["Jane Doe"], year=2020, title="A Study Of Things",
            domain="x.com", url_hash="0",
        )
        assert k == "doe2020study"


class TestBibTeX:
    def _item(self):
        return CitationItem(
            key="vaswani2017attention",
            title="Attention Is All You Need",
            authors=["Ashish Vaswani", "Noam Shazeer"],
            year=2017,
            iso_date="2017-06-12",
            url="https://arxiv.org/abs/1706.03762",
            sitename="arxiv.org",
            publisher="arxiv.org",
            accessed="2026-04-15",
        )

    def test_emits_misc_entry(self):
        out = to_bibtex(self._item())
        assert out.startswith("@misc{vaswani2017attention,")
        assert "title = {Attention Is All You Need}" in out
        assert "author = {Ashish Vaswani and Noam Shazeer}" in out
        assert "year = {2017}" in out
        assert "url = {https://arxiv.org/abs/1706.03762}" in out
        assert "urldate = {2026-04-15}" in out

    def test_escapes_special_chars(self):
        item = CitationItem(
            key="x",
            title="100% pure & raw",
            authors=[],
            year=None,
            iso_date=None,
            url="https://x/y",
        )
        out = to_bibtex(item)
        assert r"100\%" in out
        assert r"\&" in out

    def test_collection_joins(self):
        out = to_bibtex_collection([self._item(), self._item()])
        assert out.count("@misc") == 2

    def test_url_macro_not_double_escaped(self):
        """\\url{...} must survive escaping intact — regression for the
        smoke-test bug where `\\textbackslash{}url\\{...\\}` leaked through."""
        item = self._item()
        out = to_bibtex(item)
        assert r"\url{https://arxiv.org/abs/1706.03762}" in out
        assert "textbackslash" not in out


class TestCSL:
    def test_basic(self):
        item = CitationItem(
            key="doe2020study",
            title="A Study",
            authors=["Jane Doe"],
            year=2020,
            iso_date="2020-04-15",
            url="https://x/y",
            sitename="x",
        )
        d = to_csl_dict(item)
        assert d["id"] == "doe2020study"
        assert d["type"] == "webpage"
        assert d["author"] == [{"family": "Doe", "given": "Jane"}]
        assert d["issued"] == {"date-parts": [[2020, 4, 15]]}
        assert d["container-title"] == "x"

    def test_year_only(self):
        item = CitationItem(
            key="x", title="t", authors=[], year=1999, iso_date=None, url="u"
        )
        d = to_csl_dict(item)
        assert d["issued"] == {"date-parts": [[1999]]}

    def test_collection_is_valid_json(self):
        item = CitationItem(key="x", title="t", authors=[], year=None, iso_date=None, url="u")
        out = to_csl_json([item, item])
        parsed = json.loads(out)
        assert isinstance(parsed, list)
        assert len(parsed) == 2


class TestHugoFrontmatter:
    def test_emits_toml_block(self):
        item = CitationItem(
            key="doe2020study",
            title="A Study",
            authors=["Jane Doe"],
            year=2020,
            iso_date="2020-04-15",
            url="https://x/y",
            sitename="example.com",
            accessed="2026-04-15",
            description="multi\nline\ndesc",
        )
        out = to_hugo_frontmatter(item)
        assert out.startswith("+++\n")
        assert out.endswith("\n+++")
        assert 'title = "A Study"' in out
        assert "date = 2020-04-15" in out
        assert 'authors = ["Jane Doe"]' in out
        assert 'source_url = "https://x/y"' in out
        assert 'citation_key = "doe2020study"' in out
        assert "draft = true" in out
        # description newlines collapsed
        assert "multi line desc" in out

    def test_year_only_date(self):
        item = CitationItem(
            key="x", title="t", authors=[], year=1999, iso_date=None, url="u"
        )
        out = to_hugo_frontmatter(item)
        assert "date = 1999-01-01" in out


class TestCitationFromPage:
    def test_arxiv_paper(self):
        page = Page(
            id=1,
            job_id=1,
            requested_url="https://arxiv.org/abs/1706.03762",
            canonical_url="https://arxiv.org/abs/1706.03762",
            url_hash="849b16adf0d34091",
            domain="arxiv.org",
            title="Attention Is All You Need",
            author="Ashish Vaswani, Noam Shazeer",
            pub_date="2017-06-12T17:57:34+00:00",
            sitename="arxiv.org",
            language="en",
        )
        item = citation_from_page(page, accessed="2026-04-15")
        assert item.key == "vaswani2017attention"
        assert item.year == 2017
        assert item.iso_date == "2017-06-12"
        assert item.authors == ["Ashish Vaswani", "Noam Shazeer"]
        assert item.accessed == "2026-04-15"

    def test_falls_back_to_url_for_title(self):
        page = Page(
            id=1, job_id=1, requested_url="u", canonical_url="https://ex.com/x",
            url_hash="dead0000beef0000", domain="ex.com", title=None,
        )
        item = citation_from_page(page)
        assert item.title == "https://ex.com/x"
