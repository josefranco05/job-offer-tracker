"""Place recognition and the "does this area include Colombia?" decision (CLAUDE.md §7.6).

Pure functions. ``find_places`` turns text into ISO country codes / region tokens;
``evaluate_places`` decides whether the area they describe is open to someone in Colombia,
including the "LATAM (Brazil only)" trap and "anywhere except ..." exclusions.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from finder.models.offer import Verdict

HOME = "CO"

PlaceKind = Literal["region", "country", "city", "state"]

# Aliases are written folded: lowercase, no accents (see ``fold``).
_COUNTRIES: dict[str, str] = {
    "CO": "colombia",
    "US": "united states of america|united states|estados unidos|ee.uu.|eeuu|contiguous us|conus",
    "CA": "canada",
    "MX": "mexico",
    "GT": "guatemala",
    "HN": "honduras",
    "SV": "el salvador",
    "NI": "nicaragua",
    "CR": "costa rica",
    "PA": "panama",
    "VE": "venezuela",
    "EC": "ecuador",
    "PE": "peru",
    "BO": "bolivia",
    "CL": "chile",
    "AR": "argentina",
    "UY": "uruguay",
    "PY": "paraguay",
    "BR": "brazil|brasil",
    "DO": "dominican republic|republica dominicana",
    "CU": "cuba",
    "PR": "puerto rico",
    "JM": "jamaica",
    "GB": "united kingdom|great britain|england|scotland|wales|northern ireland|reino unido",
    "IE": "ireland|irlanda",
    "ES": "spain|espana",
    "PT": "portugal",
    "FR": "france|francia",
    "DE": "germany|deutschland|alemania",
    "AT": "austria",
    "CH": "switzerland|suiza",
    "IT": "italy|italia",
    "NL": "netherlands|the netherlands|paises bajos|holland",
    "BE": "belgium|belgica",
    "LU": "luxembourg",
    "DK": "denmark|dinamarca",
    "SE": "sweden|suecia",
    "NO": "norway|noruega",
    "FI": "finland|finlandia",
    "IS": "iceland",
    "EE": "estonia",
    "LV": "latvia",
    "LT": "lithuania",
    "PL": "poland|polonia",
    "CZ": "czech republic|czechia",
    "SK": "slovakia",
    "HU": "hungary",
    "RO": "romania|rumania",
    "BG": "bulgaria",
    "GR": "greece",
    "HR": "croatia",
    "SI": "slovenia",
    "RS": "serbia",
    "UA": "ukraine|ucrania",
    "MT": "malta",
    "CY": "cyprus",
    "AM": "armenia",
    "TR": "turkey|turkiye",
    "RU": "russia",
    "BY": "belarus",
    "IL": "israel",
    "AE": "united arab emirates",
    "SA": "saudi arabia",
    "QA": "qatar",
    "EG": "egypt",
    "MA": "morocco",
    "NG": "nigeria",
    "GH": "ghana",
    "KE": "kenya",
    "ZA": "south africa",
    "IN": "india",
    "PK": "pakistan",
    "BD": "bangladesh",
    "LK": "sri lanka",
    "CN": "china",
    "HK": "hong kong",
    "TW": "taiwan",
    "JP": "japan|japon",
    "KR": "south korea|korea",
    "SG": "singapore|singapur",
    "MY": "malaysia",
    "ID": "indonesia",
    "PH": "philippines|the philippines|filipinas",
    "TH": "thailand",
    "VN": "vietnam",
    "AU": "australia",
    "NZ": "new zealand",
    "IR": "iran",
    "KP": "north korea",
    "SY": "syria",
}

_REGIONS: dict[str, str] = {
    "WORLDWIDE": (
        "anywhere in the world|anywhere on earth|around the world|worldwide|world-wide|"
        "anywhere|globally|global|the world|any country|any location|"
        "cualquier parte del mundo|cualquier lugar del mundo|cualquier parte|cualquier lugar|"
        "cualquier pais|todo el mundo|a nivel mundial|mundial"
    ),
    "AMERICAS": "the americas|americas|western hemisphere|las americas",
    "LATAM": (
        "latin america and the caribbean|latin america & the caribbean|latin america|latam|"
        "latinoamerica|america latina|lat am|latin-america|iberoamerica"
    ),
    "SOUTH_AMERICA": "south america|sudamerica|suramerica|america del sur",
    "NORTH_AMERICA": "north america|norteamerica|america del norte",
    "CENTRAL_AMERICA": "central america|centroamerica",
    "EUROPE": "european union|european economic area|europe|europa|union europea",
    "EMEA": "emea",
    "APAC": "apac|asia-pacific|asia pacific|southeast asia|asia|oceania|anz",
    "AFRICA": "africa",
    "MENA": "mena|middle east",
    "NORDICS": "nordics|scandinavia",
    "DACH": "dach",
    "BENELUX": "benelux",
}

# Only cities that show up often in postings. Ambiguous ones are left out on purpose:
# "Cartagena" (also Spain), "Cali" (slang for California), "Armenia" (the country wins).
_CITIES: dict[str, str] = {
    "CO": (
        "bogota|medellin|barranquilla|bucaramanga|santiago de cali|cartagena de indias|pereira|"
        "manizales|cucuta|envigado|antioquia|cundinamarca"
    ),
    "US": (
        "new york city|new york|nyc|san francisco|bay area|los angeles|san diego|san jose, ca|"
        "palo alto|mountain view|menlo park|seattle|austin|dallas|houston|boston|chicago|denver|"
        "boulder|atlanta|miami|philadelphia|phoenix|portland|salt lake city|washington dc|"
        "washington, dc|washington, d.c.|washington d.c.|nashville|raleigh|charlotte|detroit|"
        "minneapolis|pittsburgh|las vegas|tampa|orlando|silicon valley|brooklyn"
    ),
    "CA": "toronto|vancouver|montreal|ottawa|calgary|waterloo|ontario|british columbia|quebec",
    "MX": "mexico city|ciudad de mexico|cdmx|guadalajara|monterrey",
    "BR": "sao paulo|rio de janeiro|belo horizonte|curitiba|florianopolis|porto alegre|recife",
    "AR": "buenos aires",
    "CL": "santiago de chile",
    "PE": "lima",
    "UY": "montevideo",
    "EC": "quito|guayaquil",
    "GB": "london|londres|manchester|edinburgh|bristol",
    "IE": "dublin",
    "ES": "madrid|barcelona|valencia|malaga|sevilla",
    "PT": "lisbon|lisboa|porto",
    "FR": "paris",
    "DE": "berlin|munich|munchen|hamburg|frankfurt|cologne",
    "CH": "zurich|geneva",
    "IT": "milan|rome",
    "NL": "amsterdam|rotterdam|utrecht",
    "BE": "brussels",
    "DK": "copenhagen",
    "SE": "stockholm",
    "NO": "oslo",
    "FI": "helsinki",
    "PL": "warsaw|krakow|wroclaw",
    "CZ": "prague",
    "HU": "budapest",
    "RO": "bucharest",
    "RS": "belgrade",
    "IL": "tel aviv",
    "AE": "dubai|abu dhabi",
    "IN": "bangalore|bengaluru|hyderabad|mumbai|pune|gurgaon|gurugram|new delhi|delhi|chennai",
    "JP": "tokyo",
    "KR": "seoul",
    "AU": "sydney|melbourne|brisbane",
    "PH": "manila",
}

_US_STATES = (
    "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|"
    "hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|"
    "michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
    "new mexico|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|"
    "south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington state|"
    "west virginia|wisconsin|wyoming"
)
_STATE_ABBR = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|"
    r"NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b(?!\.)"
)

# Short codes are case-sensitive: "us" in prose is a pronoun.
_CODES: dict[str, tuple[str, PlaceKind]] = {
    "USA": ("US", "country"),
    "U.S.A.": ("US", "country"),
    "U.S.A": ("US", "country"),
    "U.S.": ("US", "country"),
    "U.S": ("US", "country"),
    "US": ("US", "country"),
    "UK": ("GB", "country"),
    "U.K.": ("GB", "country"),
    "U.K": ("GB", "country"),
    "UAE": ("AE", "country"),
    "EU": ("EUROPE", "region"),
    "EEA": ("EUROPE", "region"),
    "NAMER": ("NORTH_AMERICA", "region"),
}

_SOUTH_AMERICA = frozenset({"CO", "VE", "EC", "PE", "BO", "CL", "AR", "UY", "PY", "BR"})
_LATAM_COUNTRIES = _SOUTH_AMERICA | {"MX", "GT", "HN", "SV", "NI", "CR", "PA", "DO", "CU", "PR"}
_AMERICAS = _LATAM_COUNTRIES | {"US", "CA", "JM", "NORTH_AMERICA", "CENTRAL_AMERICA"}

# Regions that include Colombia, with the codes each one contains (None = everything).
OPEN_REGIONS: dict[str, frozenset[str] | None] = {
    "WORLDWIDE": None,
    "AMERICAS": _AMERICAS,
    "LATAM": _LATAM_COUNTRIES | {"CENTRAL_AMERICA"},
    "SOUTH_AMERICA": _SOUTH_AMERICA,
}
KNOWN_CODES = frozenset(_COUNTRIES) | frozenset(_REGIONS)


@dataclass(frozen=True)
class Place:
    code: str
    kind: PlaceKind
    start: int
    end: int


@dataclass(frozen=True)
class AreaVerdict:
    verdict: Verdict
    confidence: float
    regions: tuple[str, ...]


@lru_cache(maxsize=4096)
def _fold_char(ch: str) -> str:
    if ch in (chr(0x2018), chr(0x2019)):  # curly apostrophes
        return "'"
    if ch.isspace():
        return " "
    base = unicodedata.normalize("NFKD", ch)[0].lower()
    return base if len(base) == 1 else ch


def fold(text: str) -> str:
    """Lowercase, accent-free copy of ``text`` with the same length (offsets stay valid)."""
    return "".join(_fold_char(ch) for ch in text)


def _build_aliases() -> dict[str, tuple[str, PlaceKind]]:
    table: dict[str, tuple[str, PlaceKind]] = {}
    sources: list[tuple[dict[str, str], PlaceKind]] = [
        (_CITIES, "city"),
        ({"US": _US_STATES}, "state"),
        (_COUNTRIES, "country"),
        (_REGIONS, "region"),
    ]
    for source, kind in sources:
        for code, aliases in source.items():
            for alias in aliases.split("|"):
                table[alias] = (code, kind)
    return table


_ALIASES = _build_aliases()


def _alternation(words: list[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


# A place name that qualifies something else is not a hiring area: "US time zones",
# "US-based company", "global team", "LATAM customers".
_HOURS = r"time\s?-?zones?|timezones?|hours|business hours|working hours|horari[oa]s?"
_NOT_AN_AREA = (
    rf"(?!(?:\s*-\s*based)?\s+(?:\w+\s+)?(?:{_HOURS}|business|holidays|clients?|customers?|"
    r"markets?|compan(?:y|ies)|startups?|teams?|dollars?|leaders?|brands?|organi[sz]ations?|"
    r"offices?|users|expansion|culture|workforce|community|presence|empresas?|clientes?)\b)"
)
# "Anywhere from junior to senior" isn't a place at all.
_NOT_AN_AREA += r"(?<!anywhere(?= from))"
# In a location field only hours are a qualifier: "New York Office" is still New York.
_NOT_AN_AREA_FIELD = rf"(?!\s+(?:\w+\s+)?(?:{_HOURS})\b)"


def _place_patterns(guard: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    return (
        re.compile(
            r"(?<![\w-])(?<!avenue of )(?<!avenue of the )"
            rf"(?:{_alternation(list(_ALIASES))})(?!\w){guard}"
        ),
        re.compile(rf"(?<![\w.])(?:{_alternation(list(_CODES))})(?!\w)(?i:{guard})"),
    )


_PROSE_PATTERNS = _place_patterns(_NOT_AN_AREA)
_FIELD_PATTERNS = _place_patterns(_NOT_AN_AREA_FIELD)


def find_places(text: str, *, field: bool = False) -> list[Place]:
    """Places named in ``text``, in order.

    ``field=True`` is for short location fields: there "us" means the US and ", NY" is a state.
    """
    alias_re, code_re = _FIELD_PATTERNS if field else _PROSE_PATTERNS
    places = [
        Place(*_ALIASES[m.group(0)], m.start(), m.end()) for m in alias_re.finditer(fold(text))
    ]
    code_text = text.upper() if field and len(text.upper()) == len(text) else text
    for m in code_re.finditer(code_text):
        if not any(p.start < m.end() and m.start() < p.end for p in places):
            places.append(Place(*_CODES[m.group(0)], m.start(), m.end()))
    # ", CO" is Colorado in "Denver, CO" but Colombia in "Bogotá, CO": a state code only counts
    # when nothing outside the US is named.
    if field and all(p.code == "US" for p in places):
        places += [Place("US", "state", m.start(1), m.end(1)) for m in _STATE_ABBR.finditer(text)]
    return sorted(places, key=lambda p: p.start)


_EXCEPT = re.compile(
    r"\b(?:except(?:ing)?(?: for)?|excluding|exclud(?:es|ed)|excl\.?|other than|apart from|"
    r"outside(?: of)?|not (?:in|from|including|available in)|excepto|salvo|menos|fuera de)\b"
)
_ONLY = re.compile(r"\b(?:only|exclusively|solo|solamente|unicamente|exclusivamente)\b")
_ADDITIVE = re.compile(r"\b(?:and|or|y|o|plus)\b|[&/+]")
_EXAMPLE = re.compile(
    r"\be\.?g\b|\bsuch as\b|\bincluding\b|\bincl\b|\blike\b|\bprefer|\bideally\b|\bcomo\b|"
    r"\bincluyendo\b|\bpreferib"
)
_ANYWHERE_IN = re.compile(
    r"^\s*(?:in|within|across|throughout|inside|de|en|del)\s+(?:the\s+|el\s+|la\s+|los\s+)?$"
)


def _contains(region: str, code: str) -> bool:
    members = OPEN_REGIONS[region]
    return members is None or code in members


def _codes(places: list[Place]) -> tuple[str, ...]:
    return tuple(sorted({p.code for p in places}))


def _drop_scoped_anywhere(folded: str, places: list[Place]) -> list[Place]:
    """In "anywhere in the US", "anywhere" adds nothing to "the US"."""
    out: list[Place] = []
    for i, place in enumerate(places):
        following = places[i + 1] if i + 1 < len(places) else None
        scoped = (
            place.code == "WORLDWIDE"
            and following is not None
            and following.code != "WORLDWIDE"
            and _ANYWHERE_IN.match(folded[place.end : following.start])
        )
        if not scoped:
            out.append(place)
    return out


def _split_excluded(folded: str, places: list[Place]) -> tuple[list[Place], list[Place]]:
    included, excluded = list(places), []
    for m in _EXCEPT.finditer(folded):
        close = re.compile(r"[);]|\bbut\b").search(folded, m.end())
        end = close.start() if close else len(folded)
        hit = [p for p in included if m.end() <= p.start < end]
        excluded += hit
        included = [p for p in included if p not in hit]
    return included, excluded


def _restricted(folded: str, region: Place, members: list[Place]) -> AreaVerdict | None:
    """The trap: an open region narrowed to other countries, e.g. "LATAM (Brazil only)"."""
    narrow = _codes(members)
    for m in _ONLY.finditer(folded):
        before = [p for p in (region, *members) if p.end <= m.start()]
        after = [p for p in members if p.start >= m.end()]
        bound = max(before, key=lambda p: p.end) if before else None
        if bound is region:
            return None  # "LATAM only"
        if bound is not None or after:
            return AreaVerdict("ineligible", 0.95, narrow)
    first = members[0]
    if first.start >= region.end:
        between = folded[region.end : first.start]
        tail = folded[region.end : members[-1].end + 15]
        if _ADDITIVE.search(between) or _EXAMPLE.search(tail):
            return None
        if len(narrow) == 1:
            return AreaVerdict("ineligible", 0.85, narrow)
    elif _ADDITIVE.search(folded[members[-1].end : region.start]):
        return None
    # A list of other countries ("LATAM: Mexico, Brazil") or "Brazil, LATAM": can't tell.
    return AreaVerdict("unknown", 0.4, (region.code, *narrow))


def evaluate_places(text: str, places: list[Place]) -> AreaVerdict | None:
    """Whether the area described by ``places`` (found in ``text``) includes Colombia.

    ``None`` when they don't describe an area at all.
    """
    folded = fold(text)
    included, excluded = _split_excluded(folded, _drop_scoped_anywhere(folded, places))
    if any(p.code == HOME or p.code in OPEN_REGIONS for p in excluded) and not any(
        p.code == HOME for p in included
    ):
        return AreaVerdict("ineligible", 0.95, ())
    if not included:
        return None
    if any(p.code == HOME for p in included):
        return AreaVerdict("eligible", 0.95, _codes(included))
    open_places = [p for p in included if p.code in OPEN_REGIONS]
    if not open_places:
        return AreaVerdict("ineligible", 0.95, _codes(included))
    others = [p for p in included if p.code not in OPEN_REGIONS]
    if others:
        before = [p for p in open_places if p.end <= others[0].start]
        region = before[-1] if before else open_places[0]
        members = [p for p in others if _contains(region.code, p.code)]
        # "US or LATAM": the US isn't part of LATAM, so it can't narrow it.
        if members:
            trap = _restricted(folded, region, members)
            if trap is not None:
                return trap
    explicit = any(p.code in ("LATAM", "SOUTH_AMERICA") for p in open_places)
    return AreaVerdict("eligible", 0.95 if explicit else 0.9, _codes(included))
