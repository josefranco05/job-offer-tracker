"""Pure normalization helpers (finder/CLAUDE.md §7.7): titles, locations, remote type, salary, URLs.

Everything here is a pure function so it can be table-tested without I/O.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser

from schemas.offer import RemoteType, Salary, SalaryPeriod

# --- Text ---------------------------------------------------------------------------------

_WS = re.compile(r"[ \t\r\f\v\u00a0]+")
_BLOCK_END = re.compile(
    r"(<br\s*/?>|</(?:p|div|li|h[1-6]|tr|ul|ol|section|article|blockquote|pre|table)\s*>)",
    re.IGNORECASE,
)
_LI_START = re.compile(r"<li\b[^>]*>", re.IGNORECASE)


def clean_whitespace(text: str) -> str:
    """Collapse runs of spaces per line and drop blank-line runs longer than one."""
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def html_to_text(raw_html: str | None) -> str:
    """HTML (possibly entity-escaped, as Greenhouse returns it) to readable plain text."""
    if not raw_html:
        return ""
    markup = raw_html
    if "&lt;" in markup and "<" not in markup:
        markup = html.unescape(markup)
    markup = _BLOCK_END.sub(lambda m: m.group(1) + "\n", markup)
    markup = _LI_START.sub(lambda m: m.group(0) + "- ", markup)
    tree = LexborHTMLParser(markup)
    for node in tree.css("script, style, noscript"):
        node.decompose()
    root = tree.body or tree.root
    text = root.text(deep=True, separator="", strip=False) if root is not None else ""
    return clean_whitespace(text)


def unescape_html(raw_html: str | None) -> str | None:
    """Greenhouse ``content`` is entity-escaped HTML; return real markup."""
    if raw_html is None:
        return None
    return html.unescape(raw_html) if "&lt;" in raw_html else raw_html


# --- Titles and seniority -----------------------------------------------------------------

# Precedence order: when a title has several level words, the first level listed here wins
# ("Senior Staff Engineer" → staff). Every matched word is removed from the title, except "lead".
# Semi-senior comes before senior so "Semi Senior" is consumed before the senior pattern sees it.
_SENIORITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("intern", re.compile(r"\b(intern(ship)?|pasant[ei]a?|practicante)\b", re.I)),
    ("principal", re.compile(r"\bprincipal\b", re.I)),
    ("staff", re.compile(r"\bstaff\b", re.I)),
    ("lead", re.compile(r"\b(lead|l[ií]der)\b", re.I)),
    # DECISION: in LATAM titles "Semi Senior" / "SSR" is the level between junior and senior,
    # so it maps to mid. Calling it senior would pass mid-level roles off as senior ones.
    ("mid", re.compile(r"\b(semi[\s-]?(senior|sr\.?)|ssr\.?)(?=\s|$|[,/)(-])", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|snr\.?)(?=\s|$|[,/)(-])", re.I)),
    (
        "junior",
        re.compile(r"\b(junior|jr\.?|new grad(uate)?|entry[\s-]level)(?=\s|$|[,/)(-])", re.I),
    ),
    ("mid", re.compile(r"\b(mid[\s-]?level|mid|intermediate)\b", re.I)),
]
# Roman/arabic level suffixes: "Software Engineer II".
_LEVEL_SUFFIX = re.compile(r"\s+(I{1,3}|IV|[1-4])$")
_LEVEL_MAP = {"I": "junior", "1": "junior", "II": "mid", "2": "mid", "III": "senior", "3": "senior"}
_LEVEL_MAP |= {"IV": "staff", "4": "staff"}

# Words that mark a title segment as a location/remote qualifier rather than part of the role.
_LOCATION_WORDS = re.compile(
    r"\b(remote|remoto|hybrid|h[ií]brido|on[\s-]?site|presencial|anywhere|worldwide|global|"
    r"latam|latin america|latinoam[eé]rica|americas|emea|apac|europe|eu|uk|us|usa|"
    r"united states|united kingdom|canada|mexico|m[eé]xico|brazil|brasil|argentina|chile|"
    r"colombia|peru|per[uú]|uruguay|costa rica|spain|españa|germany|portugal|india|"
    r"north america|south america|bogot[aá]|bogota|medell[ií]n|medellin|new york|nyc|ny|"
    r"san francisco|sf|bay area|london|"
    r"est|cst|pst|utc[+-]?\d*|gmt[+-]?\d*|time ?zones?|timezone)\b",
    re.I,
)
_DASHES = re.escape("-" + chr(0x2013) + chr(0x2014))  # hyphen, en dash, em dash
# What may sit between location words in a location qualifier: "Remote (US & Canada)",
# "Remote - US only", "Remoto desde Colombia", "UTC-5 to UTC-3".
_LOCATION_FILLER = re.compile(
    r"\b(and|or|y|o|only|based|first|friendly|from|in|to|within|desde|en|solo|solamente|"
    r"east coast|west coast|hours?)\b|[+-]?\d+|[\s,;/&+|.:@()\[\]" + _DASHES + "]",
    re.I,
)
_PAREN = re.compile(r"\s*[(\[]([^)\]]*)[)\]]")
_TRAILING_SEP = re.compile(rf"(?:\s*,\s*|\s+[{_DASHES}|/@:]\s+)(?P<tail>[^,{_DASHES}|/@:]+)$")
_TITLE_KEEP = re.compile(r"[^\w\s+#./&-]", re.UNICODE)


def is_location_phrase(text: str) -> bool:
    """True when ``text`` is made only of location/remote words, connectors and separators.

    ``"Remote, US & Canada"`` → True; ``"Global Payments"`` / ``"US Expansion"`` → False.
    """
    if not _LOCATION_WORDS.search(text):
        return False
    rest = _LOCATION_FILLER.sub(" ", _LOCATION_WORDS.sub(" ", text))
    return not rest.strip()


def _strip_location_parts(title: str) -> str:
    # DECISION: a segment is removed only when it is entirely a location. A segment that merely
    # contains a location word ("Global Payments", "US Expansion") names the team or product, and
    # dropping it would make distinct postings share a dedupe fingerprint and merge into one.
    title = _PAREN.sub(lambda m: "" if is_location_phrase(m.group(1)) else m.group(0), title)
    while True:
        m = _TRAILING_SEP.search(title)
        if not m or not is_location_phrase(m.group("tail")):
            break
        title = title[: m.start()]
    return title.strip()


def normalize_title(title: str) -> tuple[str, str | None]:
    """Return ``(title_normalized, seniority)``.

    ``"Sr. Backend Engineer (Remote - LATAM)"`` → ``("backend engineer", "senior")``.
    """
    base = _strip_location_parts(clean_whitespace(title))
    seniority: str | None = None
    for level, pattern in _SENIORITY_PATTERNS:
        if not pattern.search(base):
            continue
        seniority = seniority or level  # first (highest-precedence) level found wins
        # "Tech Lead" / "Líder técnico" name the role itself, so "lead" stays in the title.
        if level != "lead":
            base = pattern.sub(" ", base)
    suffix = _LEVEL_SUFFIX.search(base)
    if suffix:
        seniority = seniority or _LEVEL_MAP[suffix.group(1).upper()]
        base = base[: suffix.start()]
    base = _TITLE_KEEP.sub(" ", base.lower())
    base = re.sub(r"(?<!\w)[-/&,.]+(?!\w)", " ", base)  # dangling separators
    normalized = _WS.sub(" ", base).strip()
    return (normalized or clean_whitespace(title).lower()), seniority


# --- Company and domain -------------------------------------------------------------------

_COMPANY_SUFFIX = re.compile(
    r"[\s,]+(inc|llc|ltd|limited|gmbh|corp|corporation|co|s\.?a\.?s?|s\.?l|b\.?v|ag|plc|"
    r"pty|ltda)\.?$",
    re.I,
)
_ATS_HOSTS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
)
_SUBDOMAIN_PREFIXES = ("www.", "careers.", "jobs.", "boards.", "apply.", "work.", "join.")


def normalize_company(name: str) -> str:
    out = clean_whitespace(name).lower()
    while True:
        stripped = _COMPANY_SUFFIX.sub("", out)
        if stripped == out:
            break
        out = stripped
    out = re.sub(r"[^\w\s&+]", " ", out, flags=re.UNICODE)
    return _WS.sub(" ", out).strip()


def normalize_domain(value: str | None) -> str | None:
    """Host of a URL or bare domain, lowercased, without common career/www subdomains."""
    if not value:
        return None
    value = value.strip().lower()
    host = urlsplit(value if "://" in value else f"//{value}").hostname or ""
    host = host.rstrip(".")
    for prefix in _SUBDOMAIN_PREFIXES:
        if host.startswith(prefix) and host.count(".") >= 2:  # noqa: PLR2004
            host = host[len(prefix) :]
            break
    return host or None


def company_domain_from_url(url: str | None) -> str | None:
    """Company domain guessed from a job URL; ``None`` when the URL is hosted on an ATS."""
    domain = normalize_domain(url)
    if domain is None or any(domain == h or domain.endswith("." + h) for h in _ATS_HOSTS):
        return None
    return domain


# --- URLs ---------------------------------------------------------------------------------

_TRACKING_PARAMS = frozenset(
    {
        "gh_src",
        "lever-source",
        "lever-origin",
        "lever-via",
        "ashby_source",
        "source",
        "src",
        "ref",
        "referrer",
        "trk",
        "fbclid",
        "gclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "_hsenc",
        "_hsmi",
    }
)


def canonicalize_url(url: str) -> str:
    """Strip tracking params and fragments, lowercase scheme/host, drop default ports.

    Identifying params such as ``gh_jid`` / ``ashby_jid`` (embedded ATS boards) are kept.
    """
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower() or "https"
    host = (parts.hostname or "").lower()
    port = parts.port
    if port and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):  # noqa: PLR2004
        host = f"{host}:{port}"
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        # "&amp;utm_source=" escaped twice reads as a parameter called "amp;utm_source".
        if not (name := k.lower().removeprefix("amp;")).startswith("utm_")
        and name not in _TRACKING_PARAMS
    ]
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


# --- Locations and remote type ------------------------------------------------------------


def join_locations(locations: Iterable[str | None]) -> str | None:
    """Unique, order-preserving, ``" | "``-joined location strings."""
    seen: dict[str, str] = {}
    for loc in locations:
        if not loc:
            continue
        cleaned = clean_whitespace(loc)
        if cleaned and cleaned.lower() not in seen:
            seen[cleaned.lower()] = cleaned
    return " | ".join(seen.values()) or None


_REMOTE_HINTS: dict[str, RemoteType] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "onsite": "onsite",
    "on-site": "onsite",
    "on site": "onsite",
    "in-office": "onsite",
    "office": "onsite",
}
_HYBRID_RE = re.compile(r"\b(hybrid|h[ií]brido)\b", re.I)
_ONSITE_RE = re.compile(r"\b(on[\s-]?site|in[\s-]office|presencial)\b", re.I)
_REMOTE_RE = re.compile(
    r"\b(remote|remoto|remota|teletrabajo|anywhere|worldwide|work from home|wfh|distributed)\b",
    re.I,
)


def infer_remote_type(hint: str | None, *texts: str | None) -> RemoteType:
    """Remote type from an ATS field (``hint``) or, failing that, location/title text.

    DECISION: text without an explicit remote/hybrid/on-site keyword yields ``unknown``, not
    ``onsite``: a bare "Latin America" location is often remote, and the eligibility stage (§7.6)
    is where the call gets made.
    """
    if hint:
        mapped = _REMOTE_HINTS.get(hint.strip().lower().replace("_", "-"))
        if mapped:
            return mapped
    joined = " ".join(t for t in texts if t)
    if _HYBRID_RE.search(joined):
        return "hybrid"
    if _REMOTE_RE.search(joined):
        return "remote"
    if _ONSITE_RE.search(joined):
        return "onsite"
    return "unknown"


# --- Employment type ----------------------------------------------------------------------

_EMPLOYMENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("internship", re.compile(r"intern|pr[aá]ctica|pasant", re.I)),
    ("contractor", re.compile(r"contract|freelance|contratista|prestaci[oó]n de servicios", re.I)),
    ("part-time", re.compile(r"part[\s_-]?time|medio tiempo", re.I)),
    ("temporary", re.compile(r"\btemp(orary)?\b|temporal", re.I)),
    ("full-time", re.compile(r"full[\s_-]?time|permanent|tiempo completo|indefinido", re.I)),
]


def normalize_employment_type(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    for label, pattern in _EMPLOYMENT_PATTERNS:
        if pattern.search(value):
            return label
    return clean_whitespace(value).lower()[:32]


# --- Salary -------------------------------------------------------------------------------

_PERIOD_WORDS: list[tuple[SalaryPeriod, re.Pattern[str]]] = [
    ("hour", re.compile(r"hour|hr\b|hourly|/h\b|por hora", re.I)),
    ("month", re.compile(r"month|mo\b|monthly|mensual|al mes|/mes", re.I)),
    ("year", re.compile(r"year|yr\b|annual|annum|yearly|anual|al a[ñn]o", re.I)),
]


def normalize_period(value: str | None) -> SalaryPeriod | None:
    """Map ATS interval strings (``per-year-salary``, ``1 YEAR``, ``yearly``) to a period."""
    if not value:
        return None
    for period, pattern in _PERIOD_WORDS:
        if pattern.search(value):
            return period
    return None


def make_salary(
    minimum: float | str | None,
    maximum: float | str | None,
    currency: str | None,
    period: str | None,
) -> Salary | None:
    """Build a ``Salary`` from structured ATS fields; ``None`` when there's no amount."""
    lo, hi = _to_float(minimum), _to_float(maximum)
    if lo is None and hi is None:
        return None
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    code = currency.strip().upper() if currency and currency.strip() else None
    if code is not None and not re.fullmatch(r"[A-Z]{3}", code):
        code = _SYMBOL_CURRENCY.get(code)
    return Salary(min=lo, max=hi, currency=code, period=normalize_period(period))


def _to_float(value: float | str | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, int | float):
        return float(value) if value >= 0 else None
    try:
        number = float(value.replace(",", "").strip())
    except ValueError:
        return None
    return number if number >= 0 else None


_SYMBOL_CURRENCY: dict[str, str | None] = {
    "$": None,
    "US$": "USD",
    "USD$": "USD",
    "€": "EUR",
    "£": "GBP",
    "R$": "BRL",
}
_CODES = r"(?<![A-Za-z])(?:USD|EUR|GBP|CAD|COP|MXN|BRL|ARS|CLP|PEN|AUD)(?![A-Za-z])"
_CUR = rf"(?:{_CODES}|US\$|R\$|[$€£])"
# US grouping with optional cents ("120,000.00"), European grouping with optional cents
# ("8.000.000,00"), or a plain number ("4", "4.5").
_US_GROUPED = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
_EU_GROUPED = r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
_NUM = rf"{_US_GROUPED}|{_EU_GROUPED}|\d+(?:\.\d+)?"
_SALARY_TEXT = re.compile(
    rf"(?P<pre>{_CUR})?\s*(?P<lo>{_NUM})\s*(?P<lok>[kK])?"
    rf"\s*(?:-|\u2013|\u2014|\bto\b|\ba\b|\bhasta\b)\s*"
    rf"(?:{_CUR})?\s*(?P<hi>{_NUM})\s*(?P<hik>[kK])?"
    rf"\s*(?P<post>{_CODES})?",
    re.I,
)


def _amount(number: str) -> float:
    if re.fullmatch(_US_GROUPED, number):
        return float(number.replace(",", ""))
    if re.fullmatch(_EU_GROUPED, number):
        return float(number.replace(".", "").replace(",", "."))
    return float(number)


# DECISION: ranges whose low end is under these floors are almost always stipends, budgets or
# perks, not pay, so they're dropped (no salary beats a wrong one). Floors only, no ceilings:
# COP/CLP/ARS amounts are large, and a floor never rejects them.
_MIN_PLAUSIBLE: dict[SalaryPeriod | None, float] = {
    "hour": 5,
    "month": 300,
    "year": 5_000,
    None: 1_000,
}
_PAY_WORDS = re.compile(
    r"salary|salario|sueldo|compensation|compensaci[oó]n|remuneraci[oó]n|\bpay\b|\bbase\b|"
    r"\bOTE\b|wage|\brate\b|tarifa",
    re.I,
)
# Not "bonus"/"equity": "$120k-$150k + bonus" is a salary.
_NOT_PAY_WORDS = re.compile(
    r"stipend|budget|allowance|reimburs|per diem|auxilio|presupuesto|signing|relocation|"
    r"referral|funding|raised|revenue|valuation",
    re.I,
)


# End of a sentence: punctuation followed by whitespace (so "120,000.00" isn't one), or a newline.
_SENTENCE_BREAK = re.compile(r"[.;!?](?=\s)|\n")


def _is_plausible_pay(lo: float, period: SalaryPeriod | None, context: str) -> bool:
    if lo < _MIN_PLAUSIBLE[period]:
        return False
    return bool(_PAY_WORDS.search(context)) or not _NOT_PAY_WORDS.search(context)


def parse_salary_text(text: str | None) -> Salary | None:
    """Conservative salary range parse: needs a currency marker and an explicit range.

    DECISION: a bare ``$`` is not mapped to USD (Latin American pesos also use it); the range is
    kept with ``currency=None`` instead of guessing. Implausible ranges (see ``_MIN_PLAUSIBLE``,
    ``_NOT_PAY_WORDS``) are skipped and the search continues with the next range in the text.
    """
    if not text:
        return None
    for m in _SALARY_TEXT.finditer(text):
        pre, post = m.group("pre"), m.group("post")
        if not pre and not post:
            continue
        lo, hi = _amount(m.group("lo")), _amount(m.group("hi"))
        if m.group("hik"):
            hi *= 1000
            # "$120-150k": the k applies to both ends.
            lo *= 1000 if (m.group("lok") or lo < 1000) else 1  # noqa: PLR2004
        elif m.group("lok"):
            lo *= 1000
        if hi < lo or lo == 0:
            continue
        code = (post or pre or "").upper()
        currency = code if re.fullmatch(r"[A-Z]{3}", code) else _SYMBOL_CURRENCY.get(code)
        # Context: up to 30 chars before and 25 after, clipped to the range's own sentence so a
        # neighbouring sentence's "salary"/"stipend"/"per year" can't vouch for this range.
        before = _SENTENCE_BREAK.split(text[max(0, m.start() - 30) : m.start()])[-1]
        after = _SENTENCE_BREAK.split(text[m.end() : m.end() + 25])[0]
        window = before + m.group(0) + after
        period = normalize_period(after) or normalize_period(window)
        if not _is_plausible_pay(lo, period, window):
            continue
        return Salary(min=lo, max=hi, currency=currency, period=period)
    return None


# --- Dates --------------------------------------------------------------------------------


def parse_datetime(value: str | int | float | None) -> datetime | None:
    """ISO-8601 string or epoch milliseconds to an aware UTC datetime."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, int | float):
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError, OverflowError, OSError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
