"""Tests for adapter routing + the GenericHtmlAdapter happy path."""

from __future__ import annotations

import httpx
import pytest
import respx

from scraper.core.fetcher import Fetcher
from scraper.pipeline.adapters import (
    ArxivAdapter,
    GenericHtmlAdapter,
    PdfAdapter,
    build_adapter_chain,
    pick_adapter,
)


class TestAdapterMatching:
    def test_arxiv_matches_arxiv_url(self):
        assert ArxivAdapter.matches("https://arxiv.org/abs/1706.03762")
        assert ArxivAdapter.matches("https://arxiv.org/pdf/1706.03762.pdf")

    def test_arxiv_does_not_match_other(self):
        assert ArxivAdapter.matches("https://example.com/x") is False

    def test_pdf_matches_by_extension(self):
        assert PdfAdapter.matches("https://example.com/paper.pdf")

    def test_pdf_does_not_match_html(self):
        assert PdfAdapter.matches("https://example.com/page.html") is False

    def test_generic_is_catch_all(self):
        assert GenericHtmlAdapter.matches("https://anywhere.test") is True


class TestPickAdapterChain:
    def _chain(self, cfg):
        # we pass None for the fetcher/playwright since matches() is a classmethod
        return [
            ArxivAdapter(cfg, None),  # type: ignore[arg-type]
            PdfAdapter(cfg, None),  # type: ignore[arg-type]
            GenericHtmlAdapter(cfg, None, None),  # type: ignore[arg-type]
        ]

    def test_picks_arxiv_first(self, cfg):
        chain = self._chain(cfg)
        assert pick_adapter(chain, "https://arxiv.org/abs/2101.00001").name == "arxiv"

    def test_picks_pdf_for_pdf(self, cfg):
        chain = self._chain(cfg)
        assert pick_adapter(chain, "https://x.test/y.pdf").name == "pdf"

    def test_falls_back_to_generic(self, cfg):
        chain = self._chain(cfg)
        assert pick_adapter(chain, "https://news.test/article").name == "generic_html"

    def test_build_chain_returns_three(self, cfg):
        # build_adapter_chain wants a real Fetcher, but only for storage — pass None and skip
        chain = build_adapter_chain(cfg, None, None)  # type: ignore[arg-type]
        assert [a.name for a in chain] == ["arxiv", "pdf", "generic_html"]


@pytest.mark.asyncio
class TestGenericHtmlAdapter:
    @respx.mock
    async def test_extracts_html(self, cfg):
        html = (
            "<html><head><title>An Article</title></head>"
            "<body><h1>Heading</h1>"
            "<p>" + ("Long enough body text. " * 30) + "</p>"
            "</body></html>"
        )
        respx.get("https://blog.test/post").mock(
            return_value=httpx.Response(
                200, content=html.encode(), headers={"content-type": "text/html"}
            )
        )

        async with Fetcher(cfg) as f:
            adapter = GenericHtmlAdapter(cfg, f, playwright=None)
            result = await adapter.process("https://blog.test/post")

        assert result.fetch_result.status_code == 200
        assert result.extract_result.markdown
        # trafilatura may pick title from <title> or first <h1>; either is fine
        assert result.extract_result.title in {"An Article", "Heading"}
        assert result.used_fallback is None
