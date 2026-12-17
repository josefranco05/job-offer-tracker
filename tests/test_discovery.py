"""Career-page discovery, sitemaps and page classification: pure functions."""

from __future__ import annotations

import gzip
from datetime import UTC, datetime

import pytest
from fakes import FakeLLM, load_page

from finder.crawl.classify import PageType, PageTypeAnswer, classify_page, classify_with_llm
from finder.crawl.discovery import (
    Link,
    extract_links,
    is_career_url,
    is_posting_url,
    link_kind,
    parse_sitemap,
    rank_sitemaps,
    same_site,
    worth_fetching,
)
from finder.crawl.page import Page
from finder.llm.base import LLMDisabledError, LLMError
from finder.roles import RoleConfig, RoleFilter

ROLES = RoleFilter(RoleConfig(include=["python", "back end", "platform engineer", "data engineer"]))


@pytest.mark.parametrize(
    ("url", "career", "posting"),
    [
        ("https://acme.com/careers", True, False),
        ("https://acme.com/about/careers/", True, False),
        ("https://acme.com/join-us", True, False),
        ("https://acme.com/trabaja-con-nosotros", True, False),
        ("https://acme.com/es/empleos", True, False),
        ("https://acme.com/vacantes/ingeniero-de-datos", True, True),
        ("https://careers.acme.com/", True, False),
        ("https://careers.acme.com/senior-python-engineer", True, True),
        ("https://acme.com/careers/senior-python-engineer", True, True),
        ("https://acme.com/jobs/7896907003", True, True),
        ("https://acme.com/careers/open-roles/backend-engineer.html", True, True),
        ("https://acme.com/careers/benefits", True, False),
        ("https://acme.com/careers/life-at-acme", True, False),
        ("https://acme.com/careers/page?gh_jid=123", True, True),
        ("https://acme.com/pricing", False, False),
        ("https://acme.com/steve-jobs-biography", False, False),
    ],
)
def test_url_kinds(url: str, career: bool, posting: bool) -> None:
    assert (is_career_url(url), is_posting_url(url)) == (career, posting)


@pytest.mark.parametrize(
    ("url", "text", "expected"),
    [
        ("https://acme.com/x", "We're hiring!", "career"),
        ("https://acme.com/equipo", "Trabaja con nosotros", "career"),
        ("https://acme.com/equipo", "Únete a nosotros", "career"),
        ("https://acme.com/about", "About", None),
        ("https://acme.com/careers/guide.pdf", "Careers guide", None),
        ("https://acme.com/blog/careers-in-tech", "Careers", None),
        ("https://acme.com/de-de/careers/backend-engineer", "Backend Engineer", None),
        ("https://acme.com/login?next=/careers", "Careers", None),
    ],
)
def test_link_kind(url: str, text: str, expected: str | None) -> None:
    assert link_kind(url, text) == expected


def test_same_site() -> None:
    assert same_site("https://www.acme.com/x", "acme.com")
    assert not same_site("https://notacme.com/x", "acme.com")


def test_extract_links() -> None:
    page = Page("https://acme.com/careers", load_page("listing.html"))
    links = {link.url: link for link in extract_links(page, "acme.com")}
    assert set(links) == {
        "https://acme.com/careers/senior-python-engineer",  # tracking parameter removed
        "https://acme.com/careers/platform-engineer",
        "https://acme.com/careers/data-engineer",
        "https://acme.com/careers/account-executive",
    }  # not itself, the blog, the PDF or the other company
    first = links["https://acme.com/careers/senior-python-engineer"]
    assert (first.text, first.kind) == ("Senior Python Engineer Remote, LATAM", "posting")


def test_extract_links_survives_broken_hrefs() -> None:
    html = (
        '<base href="/careers/"><a href="http://[bad">x</a><a href="javascript:void(0)">Jobs</a>'
        '<a href="python-engineer">a</a>'
    )
    links = extract_links(Page("https://acme.com/", html), "acme.com")
    assert [link.url for link in links] == ["https://acme.com/careers/python-engineer"]


@pytest.mark.parametrize(
    ("text", "slug", "expected"),
    [
        ("Senior Python Engineer", "1234", True),
        ("Account Executive", "account-executive", False),
        ("Apply now", "account-executive", False),  # the text says nothing, the URL does
        ("Apply now", "backend-engineer", True),
        ("Learn more", "7896907003", True),  # nothing to go by: look
    ],
)
def test_worth_fetching(text: str, slug: str, expected: bool) -> None:
    assert worth_fetching(Link(f"https://acme.com/careers/{slug}", text, "posting"), ROLES) is (
        expected
    )


def test_career_links_are_always_followed() -> None:
    assert worth_fetching(Link("https://acme.com/careers", "Sales careers", "career"), ROLES)


def test_parse_sitemap() -> None:
    content = load_page("sitemap.xml").encode()
    for data in (content, gzip.compress(content)):
        sitemap = parse_sitemap(data)
        assert len(sitemap.urls) == 5  # ftp:// dropped
        assert sitemap.urls[1] == (
            "https://acme.com/careers/backend-engineer",
            datetime(2026, 12, 10, tzinfo=UTC),
        )


def test_parse_sitemap_index_and_garbage() -> None:
    index = b"<sitemapindex><sitemap><loc>https://acme.com/jobs.xml</loc></sitemap></sitemapindex>"
    assert parse_sitemap(index).children == ["https://acme.com/jobs.xml"]
    bomb = b'<!DOCTYPE x [<!ENTITY a "aaaa">]><urlset><url><loc>https://a.com/</loc></url></urlset>'
    for bad in (b"<html>not found", b"", b"\x1f\x8bbroken", bomb):
        assert parse_sitemap(bad).urls == []


def test_rank_sitemaps() -> None:
    urls = ["https://a.com/post-sitemap.xml", "https://a.com/sitemap.xml", "https://a.com/jobs.xml"]
    assert rank_sitemaps([*urls, urls[0]]) == list(reversed(urls))


# --- Classification -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fixture", "url", "postings", "expected"),
    [
        ("posting_jsonld.html", "https://acme.com/x", 1, "posting"),
        ("listing.html", "https://acme.com/x", 12, "listing"),
        ("posting_plain.html", "https://acme.com/careers/platform-engineer", 0, "posting"),
        ("listing.html", "https://acme.com/careers", 0, "listing"),
        ("posting_plain.html", "https://acme.com/careers", 0, None),  # ambiguous
        ("posting_plain.html", "https://acme.com/about", 0, "other"),
        ("cloudflare.html", "https://acme.com/careers", 0, "other"),
    ],
)
def test_classify_page(fixture: str, url: str, postings: int, expected: PageType | None) -> None:
    page = Page(url, load_page(fixture))
    links = extract_links(page, "acme.com")
    assert classify_page(page, links, postings=postings) == expected


async def test_ambiguous_pages_go_to_the_llm() -> None:
    page = Page("https://acme.com/careers", load_page("posting_plain.html"))
    llm = FakeLLM(PageTypeAnswer(page_type="posting"))
    assert await classify_with_llm(page, llm) == "posting"
    (prompt,) = llm.prompts
    assert prompt.purpose == "classify"
    assert page.url in prompt.user and page.url not in prompt.system  # cacheable prefix
    # Without an answer the page is left alone.
    assert await classify_with_llm(page, None) == "other"
    assert await classify_with_llm(page, FakeLLM(LLMError("boom"))) == "other"
    assert await classify_with_llm(page, FakeLLM(LLMDisabledError("budget"))) == "other"
