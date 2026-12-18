"""A fetched HTML page with the derived views every later stage needs, computed once."""

from __future__ import annotations

from functools import cached_property

import trafilatura
from selectolax.lexbor import LexborHTMLParser, LexborNode

from schemas.normalize import clean_whitespace, html_to_text

MAX_HTML_CHARS = 3_000_000


class Page:
    def __init__(self, url: str, html: str) -> None:
        self.url = url
        self.html = html.replace("\x00", "")[:MAX_HTML_CHARS]  # Postgres text can't hold NUL

    @cached_property
    def tree(self) -> LexborHTMLParser:
        return LexborHTMLParser(self.html)

    def _attribute(self, selector: str, name: str) -> str | None:
        node = self.tree.css_first(selector)
        value = node.attributes.get(name) if node is not None else None
        return value.strip() if value and value.strip() else None

    def meta(self, name: str) -> str | None:
        """``<meta property=... | name=...>`` content."""
        return self._attribute(f'meta[property="{name}"]', "content") or self._attribute(
            f'meta[name="{name}"]', "content"
        )

    @cached_property
    def canonical_link(self) -> str | None:
        return self._attribute('link[rel="canonical"]', "href")

    @cached_property
    def title(self) -> str:
        node = self.tree.css_first("title")
        return clean_whitespace(node.text()) if node is not None else ""

    @cached_property
    def headings(self) -> list[str]:
        """Text of every ``<h1>``."""
        texts = [_node_text(n) for n in self.tree.css("h1")]
        return [t for t in texts if t]

    @cached_property
    def visible_text(self) -> str:
        """All the text a reader would see, menus included."""
        return html_to_text(self.html)

    @cached_property
    def main_html(self) -> str | None:
        """Main content without menus and footers, as simple HTML."""
        extracted = trafilatura.extract(
            self.html,
            url=self.url,
            output_format="html",
            include_comments=False,
            include_tables=True,
            favor_recall=True,
        )
        return extracted or None

    @cached_property
    def main_text(self) -> str:
        return html_to_text(self.main_html)


def _node_text(node: LexborNode) -> str:
    return " ".join(node.text(deep=True, separator=" ").split())
