from __future__ import annotations

from datetime import UTC, datetime

import pytest

from finder.models.offer import Salary
from finder.normalize import (
    canonicalize_url,
    company_domain_from_url,
    html_to_text,
    infer_remote_type,
    join_locations,
    make_salary,
    normalize_company,
    normalize_domain,
    normalize_employment_type,
    normalize_period,
    normalize_title,
    parse_datetime,
    parse_salary_text,
)


@pytest.mark.parametrize(
    ("title", "expected", "seniority"),
    [
        ("Senior Backend Engineer", "backend engineer", "senior"),
        ("Sr. Backend Engineer (Remote - LATAM)", "backend engineer", "senior"),
        ("Senior Backend Engineer (Python) - LATAM", "backend engineer python", "senior"),
        ("Senior Software Engineer, Platform - Remote, US", "software engineer platform", "senior"),
        ("Staff Data Engineer – Colombia", "data engineer", "staff"),
        ("Data Engineer — EMEA", "data engineer", None),
        ("Principal Engineer | Remote", "engineer", "principal"),
        ("Software Engineer II", "software engineer", "mid"),
        ("Software Engineer III", "software engineer", "senior"),
        ("Jr. QA Analyst (Remote)", "qa analyst", "junior"),
        ("Tech Lead, Python", "tech lead python", "lead"),
        ("Ingeniero de Datos Senior | Remoto", "ingeniero de datos", "senior"),
        # LATAM "Semi Senior" / "SSR" is the level below senior.
        ("Desarrollador Backend Semi Senior - Bogotá", "desarrollador backend", "mid"),
        ("Desarrollador Python SSR", "desarrollador python", "mid"),
        ("Semi-Sr. Data Engineer", "data engineer", "mid"),
        ("Senior C++ / C# Developer", "c++ c# developer", "senior"),
        ("Senior Node.js Engineer @ Medellín", "node.js engineer", "senior"),
        ("Engineer - Front-end", "engineer front-end", None),
        ("Software Engineering Intern", "software engineering", "intern"),
        ("Software Engineer, New Grad", "software engineer", "junior"),
        ("Entry-Level Data Analyst", "data analyst", "junior"),
        ("Platform Engineer", "platform engineer", None),
        # Several level words: all are removed, the highest-precedence one is kept.
        ("Senior Staff Engineer", "engineer", "staff"),
        ("Senior Principal Data Engineer", "data engineer", "principal"),
        ("Senior Tech Lead", "tech lead", "lead"),
        # A segment is stripped only when it is entirely a location...
        ("Backend Engineer (Remote, US & Canada)", "backend engineer", None),
        ("Backend Engineer - Remote US only", "backend engineer", None),
        ("Backend Engineer - Remote (EST hours)", "backend engineer", None),
        ("Software Engineer - New York, NY", "software engineer", None),
        # ...not when it merely contains a location word: that names the team or product.
        ("Software Engineer - Global Payments", "software engineer global payments", None),
        ("Backend Engineer, US Expansion", "backend engineer us expansion", None),
        ("Engineer - EU Platform", "engineer eu platform", None),
        ("Software Engineer (Global Payments)", "software engineer global payments", None),
    ],
)
def test_normalize_title(title: str, expected: str, seniority: str | None) -> None:
    assert normalize_title(title) == (expected, seniority)


def test_html_to_text_handles_escaped_markup_and_lists() -> None:
    escaped = (
        "&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;"
        "&lt;ul&gt;&lt;li&gt;One&lt;/li&gt;&lt;li&gt;Two&lt;/li&gt;&lt;/ul&gt;"
    )
    assert html_to_text(escaped) == "Hello world\n- One\n- Two"
    assert html_to_text("<div>a<br>b</div><script>x()</script><p>  c  </p>") == "a\nb\nc"
    assert html_to_text(None) == ""


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "HTTPS://Boards.Greenhouse.io:443/acme/jobs/1/?gh_src=x&utm_source=li#apply",
            "https://boards.greenhouse.io/acme/jobs/1",
        ),
        (  # gh_jid identifies the job on embedded boards and must survive
            "https://www.acme.com/careers?gh_src=abc&gh_jid=123",
            "https://www.acme.com/careers?gh_jid=123",
        ),
        (
            "https://jobs.lever.co/globex/abc?lever-source=LinkedIn&lever-origin=applied",
            "https://jobs.lever.co/globex/abc",
        ),
        ("https://acme.com/jobs?b=2&a=1", "https://acme.com/jobs?a=1&b=2"),
        ("http://acme.com:8080/", "http://acme.com:8080/"),
    ],
)
def test_canonicalize_url(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Salary: $120,000 - $150,000 USD per year",
            Salary(min=120000, max=150000, currency="USD", period="year"),
        ),
        ("USD 4k-6k monthly", Salary(min=4000, max=6000, currency="USD", period="month")),
        ("$120-150k", Salary(min=120000, max=150000, currency=None, period=None)),
        (
            "Salario: COP 8.000.000 a 10.000.000 mensual",
            Salary(min=8_000_000, max=10_000_000, currency="COP", period="month"),
        ),
        (
            "€60.000–€75.000 annually",
            Salary(min=60000, max=75000, currency="EUR", period="year"),
        ),
        ("US$40 - 55 per hour", Salary(min=40, max=55, currency="USD", period="hour")),
        (  # cents
            "$120,000.00 - $150,000.00 per year",
            Salary(min=120000, max=150000, currency=None, period="year"),
        ),
        (
            "COP 8.000.000,00 - 9.500.000,50 al mes",
            Salary(min=8_000_000, max=9_500_000.5, currency="COP", period="month"),
        ),
        (
            "$120k - $150k + bonus and equity",
            Salary(min=120000, max=150000, currency=None, period=None),
        ),
        (  # the stipend is skipped, the real range later in the text is found
            "Perks: a USD 1,000 - 2,000 learning stipend. Pay: USD 90,000 - 110,000 per year.",
            Salary(min=90000, max=110000, currency="USD", period="year"),
        ),
        (  # a pay word next to the range wins over a perk word nearby
            "Base salary USD 100,000 - 120,000, plus a home office stipend",
            Salary(min=100000, max=120000, currency="USD", period=None),
        ),
        ("We offer a $500-$1,000 yearly learning stipend", None),  # below the yearly floor
        ("USD 5,000 - 10,000 signing bonus", None),  # perk word, no pay word
        ("USD 50 - 100 per month for internet", None),  # below the monthly floor
        ("$40 - $60", None),  # no period and below the unlabeled floor
        ("5 - 7 years of experience", None),  # no currency marker: not a salary
        ("Team of 10 - 12 engineers", None),
        (None, None),
    ],
)
def test_parse_salary_text(text: str | None, expected: Salary | None) -> None:
    assert parse_salary_text(text) == expected


def test_make_salary_from_structured_fields() -> None:
    assert make_salary(90000, 120000, "usd", "per-year-salary") == Salary(
        min=90000, max=120000, currency="USD", period="year"
    )
    assert make_salary("8,000", "6,000", "USD", "1 MONTH") == Salary(
        min=6000, max=8000, currency="USD", period="month"
    )
    assert make_salary(None, None, "USD", "1 YEAR") is None
    assert make_salary(50, 60, "$", "per-hour-wage") == Salary(
        min=50, max=60, currency=None, period="hour"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [("per-year-salary", "year"), ("1 YEAR", "year"), ("1 MONTH", "month"), ("hourly", "hour")],
)
def test_normalize_period(value: str, expected: str) -> None:
    assert normalize_period(value) == expected


@pytest.mark.parametrize(
    ("hint", "texts", "expected"),
    [
        ("remote", (), "remote"),
        ("on-site", ("Remote",), "onsite"),  # the ATS field wins over text
        ("Hybrid", (), "hybrid"),
        ("unspecified", ("Remote - Americas",), "remote"),
        (None, ("Bogotá, Colombia",), "unknown"),
        (None, ("Hybrid - London",), "hybrid"),
        (None, ("Remoto (Colombia)",), "remote"),
        (None, ("Austin, TX", "On-site Engineer"), "onsite"),
        (None, (None,), "unknown"),
    ],
)
def test_infer_remote_type(hint: str | None, texts: tuple[str | None, ...], expected: str) -> None:
    assert infer_remote_type(hint, *texts) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Full Time", "full-time"),
        ("FullTime", "full-time"),
        ("Contractor", "contractor"),
        ("Tiempo completo", "full-time"),
        ("Internship", "internship"),
        ("Something Else", "something else"),
        ("", None),
        (None, None),
    ],
)
def test_normalize_employment_type(value: str | None, expected: str | None) -> None:
    assert normalize_employment_type(value) == expected


def test_company_and_domain_normalization() -> None:
    assert normalize_company("Acme Labs, Inc.") == "acme labs"
    assert normalize_company("Globex S.A.S.") == "globex"
    assert normalize_domain("https://careers.acme.co.uk/x") == "acme.co.uk"
    assert normalize_domain("WWW.Acme.com") == "acme.com"
    assert normalize_domain("jobs.com") == "jobs.com"  # not a subdomain, keep it
    assert company_domain_from_url("https://job-boards.greenhouse.io/acme/jobs/1") is None
    assert company_domain_from_url("https://www.acme.com/careers?gh_jid=1") == "acme.com"


def test_join_locations_dedupes_preserving_order() -> None:
    assert join_locations(["Remote", " remote ", None, "Bogotá, Colombia"]) == (
        "Remote | Bogotá, Colombia"
    )
    assert join_locations([None, ""]) is None


def test_parse_datetime() -> None:
    assert parse_datetime("2026-11-18T09:00:00-05:00") == datetime(2026, 11, 18, 14, tzinfo=UTC)
    assert parse_datetime("2026-11-25T15:30:00.000Z") == datetime(2026, 11, 25, 15, 30, tzinfo=UTC)
    assert parse_datetime(1795000000000) == datetime.fromtimestamp(1795000000, tz=UTC)
    assert parse_datetime("2026-11-18") == datetime(2026, 11, 18, tzinfo=UTC)
    assert parse_datetime("not a date") is None
    assert parse_datetime(None) is None
