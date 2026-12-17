"""Finding job pages on a company's site (CLAUDE.md §7.2). Pure functions, no I/O.

URLs are judged by their path words and link text, in English and Spanish:
- career pages list openings ("/careers", "Trabaja con nosotros");
- posting pages sit below one ("/careers/senior-python-engineer").
"""

from __future__ import annotations

import gzip
import re
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from finder.crawl.blocks import is_login_url
from finder.crawl.page import Page
from finder.eligibility.geo import fold
from finder.normalize import canonicalize_url, parse_datetime
from finder.roles import RoleFilter

CAREER_PATHS = ("/careers", "/jobs", "/join-us", "/careers/jobs")

LinkKind = Literal["career", "posting"]

_CAREER_WORDS = (
    r"careers?|jobs?|join[ -]?(?:us|our[ -]team|the[ -]team)|openings?|"
    r"open[ -](?:positions?|roles?)|vacanc(?:y|ies)|positions|"
    r"work[ -](?:with|for|at)[ -](?:us|\w+)|(?:we[ -]?(?:are|re)[ -])?hiring|"
    r"trabaja[ -]con[ -]nosotros|trabaja[ -]en[ -]\w+|unete(?:[ -]a[ -]\w+)?|empleos?|vacantes?|"
    r"carreras?|bolsa[ -]de[ -]trabajo|ofertas[ -]de[ -](?:trabajo|empleo)"
)
_CAREER = re.compile(rf"(?<![a-z0-9])(?:{_CAREER_WORDS})(?![a-z0-9])")
_CAREER_SEGMENT = re.compile(
    rf"(?:{_CAREER_WORDS}|job[-_]?(?:board|listings?|openings?|posts?)|o|role|roles)"
)
_CAREER_HOST = re.compile(r"^(?:careers?|jobs?|empleos?|work|join|talent)\.")
# Below a career page, but not an opening.
_NOT_A_POSTING = re.compile(
    r"^(?:page|all|search|apply|benefits?|perks|culture|values|faqs?|teams?|departments?|locations?|"
    r"offices?|life.*|students?|interns?(?:hips)?|early-careers|universit.*|events?|blog|about.*|"
    r"category|categories|tags?|diversity.*|our-.*|how-we-.*|hiring-process|interview.*|rss|feed|"
    r"alerts?|privacy.*|beneficios|cultura|equipos?|\d{1,3})$"
)
_SKIP_EXTENSION = re.compile(
    r"\.(?:pdf|docx?|xlsx?|pptx?|zip|gz|png|jpe?g|gif|svg|webp|ico|mp[34]|mov|css|js|json|xml|rss|"
    r"woff2?|ics)$",
    re.I,
)
# "Apply", "Learn more": says nothing about the job it points to.
_GENERIC_TEXT = re.compile(
    r"^(?:apply.*|learn more.*|read more.*|view.*|see .*|more.*|details.*|open|job|here|go|"
    r"ver .*|postular.*|aplicar.*|mas .*|conoce.*)?$"
)
MAX_TITLE_WORDS = 14
# Articles about careers, not openings.
_EDITORIAL = re.compile(
    r"^(?:blog|news|press|articles?|stories|insights|resources|podcasts?|glossary|legal|"
    r"privacy.*|.*-privacy-(?:notice|policy)|noticias|recursos)$"
)
# Translations of pages we already read in English or Spanish ("/de-de/careers").
_OTHER_LANGUAGE = re.compile(
    r"^(?:de|fr|ja|jp|pt|it|nl|sv|ko|kr|zh|cn|pl|ru|tr|cs|da|fi|nb|hu|ro)(?:[-_][a-z]{2,4})?$"
)


@dataclass(frozen=True)
class Link:
    url: str  # canonical
    text: str
    kind: LinkKind


def same_site(url: str, site: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == site or host.endswith(f".{site}")


def _segments(url: str) -> list[str]:
    return [s for s in fold(urlsplit(url).path).split("/") if s]


def is_career_url(url: str) -> bool:
    if _CAREER_HOST.match((urlsplit(url).hostname or "").lower()):
        return True
    return any(
        _CAREER_SEGMENT.fullmatch(s.removesuffix(".html").replace("_", "-")) for s in _segments(url)
    )


def is_posting_url(url: str) -> bool:
    """A page right below a career page whose name looks like a job title or id."""
    segments = _segments(url)
    on_career_host = bool(_CAREER_HOST.match((urlsplit(url).hostname or "").lower()))
    career = [i for i, s in enumerate(segments) if _CAREER_SEGMENT.fullmatch(s.replace("_", "-"))]
    if not segments or not (career or on_career_host):
        return False
    below = segments[career[-1] + 1 :] if career else segments
    if not below or any(_NOT_A_POSTING.match(s) for s in below[:1]):
        return bool(re.search(r"(?:^|&)(?:gh_jid|job_?id|jid)=", urlsplit(url).query))
    last = below[-1].removesuffix(".html")
    return bool(re.search(r"\d{4,}|[0-9a-f]{8}-", last)) or len(re.split(r"[-_]+", last)) > 1


def link_kind(url: str, text: str) -> LinkKind | None:
    segments = _segments(url)
    if _SKIP_EXTENSION.search(urlsplit(url).path) or is_login_url(url):
        return None
    if any(_EDITORIAL.match(s) for s in segments) or (
        segments and _OTHER_LANGUAGE.match(segments[0])
    ):
        return None
    if is_posting_url(url):
        return "posting"
    if is_career_url(url) or _CAREER.search(fold(text)):
        return "career"
    return None


def extract_links(page: Page, site: str) -> list[Link]:
    """Same-site career and posting links, each URL once, with the longest text that links to it."""
    base = page.tree.css_first("base[href]")
    base_url = urljoin(page.url, (base.attributes.get("href") or "") if base is not None else "")
    found: dict[str, Link] = {}
    for node in page.tree.css("a[href]"):
        href = (node.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        try:
            url = canonicalize_url(urljoin(base_url, href))
        except ValueError:
            continue
        if not url.startswith(("http://", "https://")) or not same_site(url, site):
            continue
        text = " ".join(node.text(deep=True, separator=" ").split())
        kind = link_kind(url, text)
        if kind is None or url == canonicalize_url(page.url):
            continue
        if url not in found or len(text) > len(found[url].text):
            found[url] = Link(url, text, kind)
    return list(found.values())


def worth_fetching(link: Link, roles: RoleFilter) -> bool:
    """Whether a posting link may be for a target role.

    DECISION: a link that names another job ("Account Executive") isn't fetched at all. Its offer
    would be dropped by the same role filter, so the request would be wasted.
    """
    if link.kind != "posting":
        return True
    text = fold(link.text).strip()
    if _GENERIC_TEXT.match(text) or len(text.split()) > MAX_TITLE_WORDS:
        slug = _segments(link.url)[-1]
        return not re.search(r"[a-z]{3,}-[a-z]{2,}", slug) or roles.matches(slug.replace("-", " "))
    return roles.matches(link.text)


# --- Sitemaps -----------------------------------------------------------------------------


@dataclass
class Sitemap:
    urls: list[tuple[str, datetime | None]] = field(default_factory=list)  # (url, lastmod)
    children: list[str] = field(default_factory=list)  # of a sitemap index


MAX_SITEMAP_BYTES = 20_000_000


def _unzip(content: bytes) -> bytes:
    if not content.startswith(b"\x1f\x8b"):
        return content
    try:
        # Bounded, so a tiny file can't expand into gigabytes.
        return zlib.decompressobj(wbits=31).decompress(content, MAX_SITEMAP_BYTES)
    except zlib.error, gzip.BadGzipFile:
        return b""


def parse_sitemap(content: bytes) -> Sitemap:
    content = _unzip(content)[:MAX_SITEMAP_BYTES].lstrip()
    sitemap = Sitemap()
    if b"<!ENTITY" in content[:2000]:  # entity bombs; real sitemaps have no DTD
        return sitemap
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return sitemap
    for entry in root:
        tag = entry.tag.rsplit("}", 1)[-1]
        values = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in entry}
        location = values.get("loc", "")
        if not location.startswith(("http://", "https://")):
            continue
        if tag == "sitemap":
            sitemap.children.append(location)
        elif tag == "url":
            sitemap.urls.append((location, parse_datetime(values.get("lastmod") or None)))
    return sitemap


def rank_sitemaps(urls: Iterable[str]) -> list[str]:
    """Sitemaps named after jobs first; ones about blogs, products or images last."""

    def rank(url: str) -> int:
        path = fold(urlsplit(url).path)
        if re.search(r"job|career|position|vacan|empleo|opening", path):
            return 0
        return 2 if re.search(r"post|blog|news|product|image|video|author|tag|categor", path) else 1

    return sorted(dict.fromkeys(urls), key=rank)
