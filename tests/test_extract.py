"""Extraction cascade: JSON-LD → microdata → page text → LLM."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fakes import FakeLLM, load_page

from finder.extract.cascade import Extracted, Site, extract_page
from finder.extract.location import page_location
from llm.base import LLMDisabledError, LLMError, LLMProvider
from web.extract.jsonld import extract_jsonld, find_job_postings, lenient_loads
from web.extract.llm import ExtractedPosting
from web.extract.microdata import extract_microdata, page_title
from web.extract.structured import structured_postings
from web.page import Page

NOW = datetime(2026, 12, 17, 12, tzinfo=UTC)
ACME = Site("acme.com", "Acme")
URL = "https://acme.com/careers/senior-python-engineer"


def _script(body: str) -> Page:
    return Page(URL, f'<script type="application/ld+json">{body}</script>')


async def _extract(
    page: Page, *, site: Site = ACME, is_posting: bool = True, llm: LLMProvider | None = None
) -> list[Extracted]:
    method, postings = structured_postings(page)
    return await extract_page(
        page,
        site,
        requested_url=page.url,
        method=method,
        postings=postings,
        is_posting=is_posting,
        now=NOW,
        llm=llm,
    )


# --- JSON-LD ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('{"a": [1, 2,],}', {"a": [1, 2]}),
        ('{"a": "line\nbreak"}', {"a": "line\nbreak"}),
        ('<!-- {"a": 1} -->', {"a": 1}),
        ('//<![CDATA[\n{"a": 1}\n//]]>', {"a": 1}),
        ('{"a": 1};', {"a": 1}),
        ("{&quot;a&quot;: 1}", {"a": 1}),
        ('// comment\n{"a": "http://x.com"}', {"a": "http://x.com"}),
        ("{nope", None),
    ],
)
def test_lenient_loads(text: str, expected: Any) -> None:
    assert lenient_loads(text) == expected


@pytest.mark.parametrize(
    ("body", "titles"),
    [
        ('{"@type": "JobPosting", "title": "A"}', ["A"]),
        ('[{"@type": "WebSite"}, {"@type": ["Thing", "JobPosting"], "title": "A"}]', ["A"]),
        ('{"@graph": [{"@type": "schema:JobPosting", "title": "A"}]}', ["A"]),
        ('{"@type": "WebPage", "mainEntity": {"@type": "http://schema.org/JobPosting",'
         ' "title": "A"}}', ["A"]),
        ('{"@type": "ItemList", "itemListElement": [{"item": {"@type": "JobPosting",'
         ' "title": "A"}}, {"item": {"@type": "JobPosting", "title": "B"}}]}', ["A", "B"]),
        ('{"@type": "JobPosting", "title": "A",', []),
        ('{"@type": "Article", "headline": "JobPosting"}', []),
    ],
)  # fmt: skip
def test_find_job_postings(body: str, titles: list[str]) -> None:
    assert [p["title"] for p in find_job_postings(_script(body))] == titles


def test_jsonld_fields() -> None:
    (posting,) = extract_jsonld(Page(URL, load_page("posting_jsonld.html")))
    raw = posting.raw
    assert (raw.title, raw.company, raw.company_domain) == (
        "Senior Python Engineer",
        "Acme",
        "acme.com",
    )
    assert raw.salary is not None
    assert (raw.salary.min, raw.salary.max, raw.salary.currency, raw.salary.period) == (
        90000,
        120000,
        "USD",
        "year",
    )
    assert raw.date_posted == datetime(2026, 12, 1, tzinfo=UTC)
    assert posting.valid_through == datetime(2027, 3, 1, tzinfo=UTC)
    assert posting.location.telecommute
    assert posting.location.applicant_locations == ("Colombia", "Mexico")


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ('"Bogota, Colombia"', "Bogota, Colombia"),
        ('{"@type": "Place", "address": "Lima, Peru"}', "Lima, Peru"),
        ('{"address": {"addressLocality": "Cali", "addressCountry": {"name": "Colombia"}}}',
         "Cali, Colombia"),
        ('{"address": {"addressLocality": "N/A", "addressCountry": "CO"}}', "CO"),
        ('{"address": []}', None),
        ("null", None),
    ],
)  # fmt: skip
def test_jsonld_places(location: str, expected: str | None) -> None:
    page = _script(f'{{"@type": "JobPosting", "title": "A", "jobLocation": {location}}}')
    (posting,) = extract_jsonld(page)
    assert posting.raw.location_raw == expected


def test_jsonld_odd_types_do_not_crash() -> None:
    body = (
        '{"@type": "JobPosting", "title": {"@value": "Dev &amp; Ops"}, "baseSalary": "a lot",'
        ' "hiringOrganization": "Acme", "datePosted": "soon", "employmentType": null}'
    )
    (posting,) = extract_jsonld(_script(body))
    assert posting.raw.title == "Dev & Ops"
    assert (posting.raw.company, posting.raw.salary, posting.raw.date_posted) == (
        "Acme",
        None,
        None,
    )


# --- Microdata and page text --------------------------------------------------------------


def test_microdata() -> None:
    (posting,) = extract_microdata(Page(URL, load_page("posting_microdata.html")))
    assert (posting.raw.title, posting.raw.company) == ("Data Engineer", "Globex")
    assert posting.raw.location_raw == "Bogotá, Colombia"
    assert posting.raw.date_posted == datetime(2026, 12, 2, tzinfo=UTC)
    assert extract_microdata(Page(URL, load_page("posting_plain.html"))) == []


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<h1>Data Engineer</h1><title>x</title>", "Data Engineer"),
        ("<title>Data Engineer | Acme</title>", "Data Engineer"),
        ("<title>Acme - Data Engineer</title>", "Data Engineer"),
        ("<title>Data Engineer at Acme</title>", "Data Engineer"),
        ("<h1>One</h1><h1>Two</h1><meta property='og:title' content='Data Engineer'>",
         "Data Engineer"),
        ("<title>Acme</title>", None),
        ("<p>nothing</p>", None),
    ],
)  # fmt: skip
def test_page_title(html: str, expected: str | None) -> None:
    assert page_title(Page(URL, html), "Acme") == expected


@pytest.mark.parametrize(
    ("below", "link_text", "expected"),
    [
        ("<p>Engineering</p><p>Remote, U.S.</p>", None, "Remote, U.S."),
        ("<p>Location</p><p>The Moon</p>", None, "The Moon"),
        ("<p>We build tools</p>", "Data Engineer US Remote", "US Remote"),
        ("<p>We build tools</p>", "Data Engineer - Bogotá", "Bogotá"),
        ("<p>We build tools</p>", "Data Engineer Full time", None),
        # Once the text of the posting starts, places are no longer the job's location.
        (f"<p>{'We are a team of engineers. ' * 8}</p><p>Germany</p>", None, None),
    ],
)
def test_page_location(below: str, link_text: str | None, expected: str | None) -> None:
    page = Page(URL, f"<h1>Data Engineer</h1>{below}")
    assert page_location(page, "Data Engineer", link_text) == expected


# --- The cascade --------------------------------------------------------------------------


async def test_jsonld_wins() -> None:
    llm = FakeLLM(LLMError("must not be called"))
    (found,) = await _extract(Page(URL, load_page("posting_jsonld.html")), llm=llm)
    offer = found.offer
    assert (offer.extraction_method, offer.source_type) == ("jsonld", "crawl")
    assert offer.canonical_url == URL
    assert offer.company_domain == "acme.com"
    assert offer.remote_type == "remote"
    assert not found.expired
    assert llm.prompts == []


async def test_expired_posting() -> None:
    html = load_page("posting_jsonld.html").replace("2027-03-01", "2026-12-01")
    (found,) = await _extract(Page(URL, html))
    assert found.expired


async def test_another_companys_posting_keeps_its_company() -> None:
    (found,) = await _extract(
        Page("https://jobboard.com/jobs/data-engineer-1", load_page("posting_microdata.html")),
        site=Site("jobboard.com"),
    )
    assert (found.offer.company, found.offer.company_domain) == ("Globex", None)
    assert found.offer.extraction_method == "microdata"


async def test_jsonld_without_description_is_completed_from_the_page() -> None:
    html = load_page("posting_plain.html").replace(
        "</head>",
        '<script type="application/ld+json">{"@type": "JobPosting", "title": "Platform Engineer"}'
        "</script></head>",
    )
    (found,) = await _extract(Page(URL, html))
    assert found.offer.extraction_method == "jsonld"
    assert found.offer.company == "Acme"
    assert "billing platform" in found.offer.description_text


async def test_page_without_markup() -> None:
    (found,) = await _extract(Page(URL, load_page("posting_plain.html")))
    offer = found.offer
    assert (offer.title, offer.company, offer.location_raw) == (
        "Platform Engineer",
        "Acme",
        "Remote - LATAM",
    )
    assert offer.extraction_method == "microdata"
    assert "billing platform" in offer.description_text
    assert "Log in" not in offer.description_text


async def test_canonical_to_the_homepage_is_ignored() -> None:
    html = load_page("posting_plain.html").replace(
        "</head>", '<link rel="canonical" href="https://acme.com/"></head>'
    )
    (found,) = await _extract(Page(URL, html))
    assert found.offer.canonical_url == URL


async def test_listing_with_markup_yields_only_jobs_with_their_own_page() -> None:
    job = '{{"@type": "JobPosting", "title": "{0}", "url": "{1}", "description": "{2}"}}'
    text = "Build and run Python services with a small team of engineers. " * 3
    body = ",".join([job.format("Python Engineer", "/careers/python-engineer", text),
                     job.format("Data Engineer", "", text)])  # fmt: skip
    page = Page("https://acme.com/careers", f'<script type="application/ld+json">[{body}]</script>')
    found = await _extract(page, is_posting=False)
    assert [e.offer.canonical_url for e in found] == ["https://acme.com/careers/python-engineer"]


# --- LLM ----------------------------------------------------------------------------------

# Two headings and a useless <title>, so nothing but the LLM can tell which is the job.
_HARD = Page(
    URL,
    load_page("posting_plain.html")
    .replace("<h1>", "<h1>Acme</h1><h1>")
    .replace("Platform Engineer | Acme", "Acme"),
)
_ANSWER = ExtractedPosting(
    is_posting=True,
    title="Platform Engineer",
    company=None,
    location="Remote - LATAM",
    workplace="remote",
    employment_type="full-time",
    salary="USD 5,000 - 7,000 per month",
)


async def test_llm_is_the_last_resort() -> None:
    llm = FakeLLM(_ANSWER)
    (found,) = await _extract(_HARD, llm=llm)
    offer = found.offer
    assert (offer.extraction_method, offer.title, offer.company) == (
        "llm",
        "Platform Engineer",
        "Acme",
    )
    assert offer.location_raw == "Remote - LATAM"
    assert offer.salary is not None and offer.salary.period == "month"
    (prompt,) = llm.prompts
    assert prompt.purpose == "extract" and URL not in prompt.system


@pytest.mark.parametrize(
    "answer",
    [
        _ANSWER.model_copy(update={"title": "Chief Wizard"}),  # not on the page: made up
        _ANSWER.model_copy(update={"is_posting": False}),
        _ANSWER.model_copy(update={"title": None}),
        LLMError("boom"),
        LLMDisabledError("budget"),
    ],
)
async def test_llm_answers_that_are_not_used(answer: ExtractedPosting | Exception) -> None:
    assert await _extract(_HARD, llm=FakeLLM(answer)) == []


async def test_no_llm_no_offer() -> None:
    assert await _extract(_HARD) == []
