"""Eligibility rules in English and Spanish (CLAUDE.md §7.6). Pure functions, no I/O.

- ``assess_location``: the ATS / JSON-LD location field.
- ``assess_title``: location qualifiers in the title ("... (Remote - LATAM)").
- ``scan_text``: hiring-area statements in the description. A place name only counts next to a
  hiring phrase ("must reside in", "open to candidates in"), so "our customers in Brazil" or
  "headquartered in New York" decide nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from common.text import fold
from finder.eligibility.geo import (
    HOME,
    KNOWN_CODES,
    AreaVerdict,
    Place,
    evaluate_places,
    find_places,
)
from schemas.normalize import is_location_phrase
from schemas.offer import RemoteType, Verdict

MAX_EVIDENCE = 500
_HOME_AREAS = frozenset({HOME, "LATAM", "SOUTH_AMERICA"})


@dataclass(frozen=True)
class Signal:
    """One piece of evidence. ``evidence`` is a verbatim slice of the source."""

    rule: str
    verdict: Verdict
    confidence: float
    regions: tuple[str, ...]
    evidence: str
    company_wide: bool = False  # states a policy of the company, not just of this role
    cities_only: bool = False  # the location field lists cities, no country or region

    @property
    def names_home(self) -> bool:
        """Eligible because Colombia or Latin America is named, not just "anywhere"."""
        return self.verdict == "eligible" and bool(_HOME_AREAS & set(self.regions))


# --- Location field -----------------------------------------------------------------------

_REMOTE_WORD = re.compile(r"\b(?:remote|remoto|remota|distributed|home based|work from home)\b")
_SEGMENT = re.compile(r"\s*[|;]\s*")


def _segment_verdict(segment: str) -> AreaVerdict | None:
    if segment.strip() in KNOWN_CODES:  # bare ISO code, as JSON-LD often has
        code = segment.strip()
        return evaluate_places(code, [Place(code, "country", 0, len(code))])
    return evaluate_places(segment, find_places(segment, field=True))


def assess_location(location: str | None, remote_type: RemoteType) -> Signal | None:
    """Verdict from a location field; ``None`` when it doesn't say who can apply.

    Segments (``|`` / ``;``) are alternatives: "United States | Colombia" is open to Colombia.
    """
    text = (location or "").strip()
    segments = [(s, _segment_verdict(s)) for s in _SEGMENT.split(text) if s]
    found = [(s, v) for s, v in segments if v is not None]
    regions = tuple(sorted({r for _, v in found for r in v.regions}))
    if remote_type in ("hybrid", "onsite"):
        return _assess_office(text, [v for _, v in found], regions)
    if not found:
        return None
    if any(v.verdict == "eligible" for _, v in found):
        return _assess_open(text, segments, regions, remote_type)
    if any(v.verdict == "unknown" for _, v in found):
        return None
    first_is_bare_remote = segments[0][1] is None and _REMOTE_WORD.search(fold(segments[0][0]))
    if first_is_bare_remote and all(_is_city(s) for s, _ in found):
        # DECISION: "Remote | New York, NY" may be a remote job listed under the HQ office, so the
        # description decides. "Remote | United States" is a hiring area and counts.
        return None
    confidence = 0.95 if remote_type == "remote" else 0.9
    cities_only = all(_is_city(s) or _looks_like_city(s) for s, _ in found)
    return Signal("location", "ineligible", confidence, regions, text, cities_only=cities_only)


def _assess_office(text: str, found: list[AreaVerdict], regions: tuple[str, ...]) -> Signal | None:
    verdicts = {v.verdict for v in found}
    if "eligible" in verdicts:
        # DECISION: an office job in Colombia isn't a remote role, but it isn't barred to the owner
        # either. It stays `unknown`: out of the default view, visible with --all.
        return Signal("office_in_home_area", "unknown", 0.5, regions, text)
    if "unknown" in verdicts:
        return None
    return Signal("office_elsewhere", "ineligible", 0.95 if found else 0.7, regions, text)


def _assess_open(
    text: str,
    segments: list[tuple[str, AreaVerdict | None]],
    regions: tuple[str, ...],
    remote_type: RemoteType,
) -> Signal | None:
    opened = [(s, v) for s, v in segments if v is not None and v.verdict == "eligible"]
    explicit = [v for _, v in opened if _HOME_AREAS & set(v.regions)]
    first = segments[0][1]
    if not explicit and first is not None and first.verdict == "ineligible":
        return None  # "Remote - US | Americas": the second one is often just an office group
    if remote_type == "unknown" and all(_is_home_city(s) for s, _ in opened):
        return None  # "Bogotá, Colombia" with no remote marker is probably an office
    confidence = max(v.confidence for v in explicit or [v for _, v in opened])
    if remote_type == "unknown":
        confidence = round(confidence - 0.15, 2)
    return Signal("location", "eligible", confidence, regions, text)


def _is_city(segment: str) -> bool:
    return any(p.kind == "city" for p in find_places(segment, field=True))


def _looks_like_city(segment: str) -> bool:
    """A town that isn't in our tables: "Rosario, Santa Fe, Argentina"."""
    first, comma, _ = segment.partition(",")
    return bool(comma and not _REMOTE_WORD.search(fold(segment)) and not find_places(first))


def _is_home_city(segment: str) -> bool:
    return any(p.kind == "city" and p.code == HOME for p in find_places(segment, field=True))


_TITLE_SPLIT = re.compile("[()\\[\\]|]|\\s[-\u2013\u2014]\\s|,\\s")


def assess_title(title: str) -> Signal | None:
    """Location qualifiers in the title. Parts that only mention a place are ignored."""
    parts = [p.strip() for p in _TITLE_SPLIT.split(title)[1:] if p and is_location_phrase(p)]
    if not parts:
        return None
    joined = ", ".join(parts)
    area = evaluate_places(joined, find_places(joined, field=True))
    if area is None or area.verdict == "unknown":
        return None
    return Signal("title", area.verdict, min(area.confidence, 0.85), area.regions, title)


# --- Description text ---------------------------------------------------------------------

# Sentence ends, but not the dots in "U.S. citizens" / "e.g. Brazil".
_SENTENCE_END = re.compile(r"(?<!\b[A-Za-z]\.[A-Za-z])[.!?](?=\s)|\n")

# Words allowed between a hiring phrase and the place, and between places of one list.
_FILLER = re.compile(
    r"^(?:[\s,;:()/&+.'\"*\-\u2013\u2014]|\b(?:the|a|an|and|or|y|o|e|in|of|from|to|within|across|"
    r"throughout|for|on|one|any|anywhere|either|both|following|these|our|near|around|legally|"
    r"some|certain|select|central|countries|country|locations?|regions?|areas?|states?|cities|city|time|fully|100|only|"
    r"based|located|currently|permanently|remote|remotely|eligible|"
    r"excluding|except|excepto|salvo|outside|other|than|not|"
    r"en|de|del|desde|el|la|los|las|un|una|cualquier|pais|paises|siguientes|uno|"
    r"such|as|like|including|eg|ie|preferably|ideally|solo|unicamente)\b)*$"
)
_MAX_GAP = 60

_REQUIRE = re.compile(
    r"\b(?:must|needs? to|have to|has to|required to|requires? (?:you|candidates|applicants) to)"
    r" (?:\w+ ){0,3}?(?:based|located|residents?|reside|residing|live|living|be|work|working)\b"
    r"(?= (?:\w+ ){0,2}?(?:in|of|within|from|inside)\b)"
    r"|\b(?:authori[sz]ed|authori[sz]ation|eligible|eligibility|right|permitted|permission)"
    r" to (?:\w+ )?work\b(?: \w+){0,3}?(?= (?:in|within|for)\b)"
    r"|\bwork (?:authori[sz]ation|permit|visa) (?=(?:in|for)\b)"
    r"|\b(?:debe[ns]?|deberas?|deberan?|tienes? que|es necesario|indispensable|requisito:?)"
    r" (?:\w+ ){0,3}?(?:residir|vivir|radicar|ubicad[oa]s?|radicad[oa]s?|basad[oa]s?)\b"
    r"|\b(?:residir|residentes?|residencia|ubicad[oa]s?|radicad[oa]s?) (?=en\b)"
    r"|\bpermiso (?:de trabajo|para trabajar|legal para trabajar) (?=en\b)"
)
# Remote scope: immediately followed by the area.
_SCOPE = re.compile(
    r"\b(?:remote|remoto|remota|remotely|remotamente|teletrabajo|anywhere)\b"
    r"(?: (?:role|position|job|work|opportunity|trabajo|posicion))?"
    r"|(?:^|\b(?:job |work |role )?)(?:locations?|ubicacion|lugar de trabajo)(?=\s*:)"
)
_OPEN_TO = re.compile(
    r"\b(?:candidates?|applicants?|applications?|talent|engineers?|developers?|people|persons?|"
    r"professionals|contractors|anyone|someone|individuals|candidat[oa]s?|personas?|"
    r"profesionales|talento|ingenier[oa]s?|desarrollador(?:es|as?)?)"
    r"(?: \w+){0,2}?(?= (?:in|from|across|within|throughout|en|de|desde|anywhere)\b)"
    r"|\b(?:open to|hiring|hire|recruiting|recruit|contratamos|contratando|buscamos)"
    r"(?: \w+){0,4}?(?= (?:in|from|across|within|throughout|en|de|desde|anywhere|globally|"
    r"worldwide)\b)"
    r"|\bopen to\b"
    r"|\b(?:work|working|trabaja|trabajar|trabajo)(?: (?:remotely|from home|remoto|remotamente))?"
    r"(?= (?:from|desde)\b)"
)
_HIRING_VERB = re.compile(r"open to|hir|recruit|contrata|busca|work|trabaj")
# "Brazil residents only", "US-only", "LATAM only"
_PLACE_ONLY = re.compile(
    r"^\s*-?\s*(?:based)?\s*(?:residents?|citizens?|nationals?|candidates?|applicants?|remote)?"
    r"\s*-?\s*\bonly\b"
)
_PLACE_PEOPLE = re.compile(
    r"^(?:\s*-\s*based)?\s+(?:candidates?|applicants?|residents?|talent|engineers?|developers?|"
    r"contractors?|professionals)\b|^\s*-\s*based\b"
)

_US = r"(?:\bU\.?S\.?A?\.?|\b[Uu]nited [Ss]tates|\b[Aa]merican)"
_US_STATUS = re.compile(
    rf"{_US}\s+(?:[Cc]itizen(?:s|ship)?|[Pp]ersons?\b|[Nn]ationals?|[Pp]ermanent [Rr]esident|"
    r"[Ww]ork [Aa]uthori[sz]ation|[Gg]reen [Cc]ard)"
)
_W2 = re.compile(r"(?<![\w-])W-?2\b(?!\s*(?:kg|\d))")
_CLEARANCE = re.compile(
    r"\b(?:security|secret|top secret|ts/sci|public trust|government|federal|active) clearance\b"
)
_CLEARANCE_NOT_NEEDED = re.compile(
    r"\b(?:no|not|without|isn't)\b.{0,40}\bclearance\b|\bclearance\b.{0,40}\bnot\b"
)

_NEGATION = (
    r"(?:unable to|not able to|cannot|can not|can't|do not|don't|does not|doesn't|are not|aren't|"
    r"will not|won't|not currently|no longer|no podemos|no contratamos)"
)
_HIRE = r"(?:hir\w+|employ\w*|consider\w*|accept\w*|recruit\w*|engag\w+|contratar|contratamos)"
_NOT_OUTSIDE = re.compile(rf"\b{_NEGATION}\b.{{0,60}}?\b{_HIRE}\b.{{0,60}}?\boutside(?: of)?\b")
_NOT_IN = re.compile(
    rf"\b(?:{_NEGATION}\b.{{0,40}}?\b{_HIRE}|no contratamos|not (?:open|available) to)\b"
    r"(?: \w+){0,6}?(?= (?:in|from|en|de)\b)"
)
_ONLY_HIRE = re.compile(
    rf"\b(?:only|solo|solamente|unicamente) (?:\w+ ){{0,3}}?{_HIRE}\b(?: \w+){{0,5}}?"
    r"(?= (?:in|within|from|across|en|de)\b)"
)
_COMPANY_SUBJECT = re.compile(r"\b(?:we|our company|no podemos|no contratamos|contratamos)\b")
_ROLE_SCOPE = re.compile(r"\b(?:this|the) (?:role|position|job|opening)\b|\best[ea] (?:rol|puesto)")

# Sentences that name places for other reasons: pay transparency, legal notices, conditionals.
_IGNORE = re.compile(
    r"\b(?:salary|salaries|pay range|base pay|compensation|wage|benefits?|401|privacy|ordinance|"
    r"fair chance|pursuant|equal opportunity|e-verify|disclosure)\b"
    r"|^\W*(?:headquarters|headquartered|hq|sede)\b"  # where the company is, not who can apply
    r"|^\W*(?:if you|if hired|if located|for (?:\S+ ){0,4}(?:applicants|candidates|residents|"
    r"employees|roles|hires|positions)\b|(?:applicants|candidates|residents) (?:in|of) )"
)
# "Work from anywhere 4 weeks a year" is a perk.
_PERK = re.compile(
    r"\b(?:\d+|one|two|three|four|six|eight|several|few)\W{0,3}(?:business |working )?"
    r"(?:weeks?|days?|months?|semanas?|dias?|meses)\b|\bper year\b|\bperks?\b"
)
# "Share files securely from anywhere" is about the product. In a long sentence, "anywhere" and
# "worldwide" count only next to a word about work.
_WORK_CONTEXT = re.compile(
    r"\b(?:work|working|job|role|position|remote|remotely|hir(?:e|es|ing)|recruit\w*|candidates?|"
    r"applicants?|appl(?:y|ications?)|live|living|based|located?|location|employees?|"
    r"team members?|teammates|join us|trabaj\w+|puesto|remot[oa]|viv\w+|contrat\w+|postul\w+)\b"
)
_SHORT_SENTENCE = 60
_OFFICE = re.compile(r"\b(?:on-?\s?site|in-person|in[- ](?:the |our )?(?:\w+ )?office|hybrid)\b")
_OFFICE_DAYS = re.compile(
    r"\b(?:\d|one|two|three|four|five)\+? days?\b.{0,20}\b(?:week|office|on-?site)\b"
)
_OFFICE_OPTIONAL = re.compile(r"\b(?:optional|not required|or remote|occasional|no )\b")

# Hints that a US company hires abroad. Alone they prove little; together they add up.
_HINTS: list[tuple[str, float, re.Pattern[str]]] = [
    ("nearshore", 3, re.compile(r"\bnear-?\s?shor(?:e|ing)\b")),
    (
        "eor",
        2,
        re.compile(r"\bemployer of record\b|\bEOR\b|\bDeel\b|\bRemote\.com\b|\bOyster(?: ?HR)?\b"),
    ),
    (
        "timezone",
        1,
        re.compile(
            r"\b(?:est|edt|et|cst|cdt|ct|eastern|central|us|u\.s\.|utc ?-[3-6]|gmt ?-[3-6])\b"
            r".{0,25}\b(?:overlap|hours|time ?zones?)\b|\boverlap\b.{0,30}\b(?:est|et|cst|us|"
            r"eastern|central|u\.s\.)\b"
        ),
    ),
    (
        "contractor",
        1,
        re.compile(r"\b(?:independent contractor|contractor|contratista|prestacion de servicios)"),
    ),
]
_HINT_THRESHOLD = 3


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    start = 0
    for m in _SENTENCE_END.finditer(text):
        out.append(text[start : m.end()].strip())
        start = m.end()
    out.append(text[start:].strip())
    return [s for s in out if s]


def _rebase(places: list[Place], offset: int) -> list[Place]:
    return [Place(p.code, p.kind, p.start - offset, p.end - offset) for p in places]


def _area_after(
    sentence: str, folded: str, places: list[Place], start: int, max_gap: int = _MAX_GAP
) -> AreaVerdict | None:
    """Evaluate the list of places that directly follows position ``start``."""
    phrase: list[Place] = []
    cursor = start
    for p in places:
        if p.start < cursor:
            continue
        gap = folded[cursor : p.start]
        if len(gap) > max_gap or not _FILLER.match(gap):
            break
        phrase.append(p)
        cursor = p.end
    if not phrase:
        return None
    # Rebase onto the phrase so words elsewhere in the sentence ("only", "except") don't leak in.
    end = cursor + 20
    return evaluate_places(sentence[start:end], _rebase(phrase, start))


@dataclass(frozen=True)
class _Sentence:
    """One sentence with its folded copy and places, so each rule doesn't recompute them."""

    raw: str
    folded: str
    places: list[Place]

    @property
    def states_company_policy(self) -> bool:
        return bool(_COMPANY_SUBJECT.search(self.folded)) and not _ROLE_SCOPE.search(self.folded)

    def area_after(self, start: int, max_gap: int = _MAX_GAP) -> AreaVerdict | None:
        return _area_after(self.raw, self.folded, self.places, start, max_gap)

    def signals(
        self, rule: str, area: AreaVerdict | None, cap: float, *, company_wide: bool = False
    ) -> list[Signal]:
        if area is None or area.verdict == "unknown":
            return []
        confidence = min(area.confidence, cap)
        evidence = self.raw[:MAX_EVIDENCE]
        return [Signal(rule, area.verdict, confidence, area.regions, evidence, company_wide)]


def _status_rules(s: _Sentence) -> list[Signal]:
    """Requirements that rule the owner out without naming a hiring area."""
    out: list[Signal] = []
    if _US_STATUS.search(s.raw) and "regardless of" not in s.folded:
        out += s.signals("us_status", AreaVerdict("ineligible", 0.95, ("US",)), 0.95)
    if _W2.search(s.raw):
        out += s.signals("w2", AreaVerdict("ineligible", 0.85, ("US",)), 0.85)
    if _CLEARANCE.search(s.folded) and not _CLEARANCE_NOT_NEEDED.search(s.folded):
        out += s.signals("clearance", AreaVerdict("ineligible", 0.9, ()), 0.9)
    return out


def _negated_hiring(s: _Sentence) -> list[Signal] | None:
    """ "We can't hire outside X" / "we don't hire in X"; ``None`` when the sentence isn't one."""
    company_wide = s.states_company_policy
    if m := _NOT_OUTSIDE.search(s.folded):
        return s.signals("not_outside", s.area_after(m.end()), 0.95, company_wide=company_wide)
    if m := _NOT_IN.search(s.folded):
        area = s.area_after(m.end())
        if area is None or area.verdict != "eligible":
            return []  # some other place is barred, which says nothing about Colombia
        barred = AreaVerdict("ineligible", 0.95, ())
        return s.signals("not_in", barred, 0.95, company_wide=company_wide)
    return None


def _area_rules(s: _Sentence) -> list[Signal]:
    out: list[Signal] = []
    if m := _ONLY_HIRE.search(s.folded):
        area = s.area_after(m.end())
        out += s.signals("only_hire_in", area, 0.95, company_wide=s.states_company_policy)
    for m in _REQUIRE.finditer(s.folded):
        out += s.signals("must_be_in", s.area_after(m.end()), 0.9)
    for m in _SCOPE.finditer(s.folded):
        # "anywhere" is itself a place: start at it, so "anywhere in the US" stays scoped.
        start = m.start() if m.group(0).startswith("anywhere") else m.end()
        out += s.signals("remote_scope", s.area_after(start, 25), 0.9)
    for m in _OPEN_TO.finditer(s.folded):
        # DECISION: "engineers across the US and Europe" often describes the current team, so this
        # pattern is only trusted when it opens the role to Colombia, never to close it.
        area = s.area_after(m.end())
        anywhere = area is not None and area.regions == ("WORLDWIDE",)
        if anywhere and not _HIRING_VERB.match(m.group(0)):
            continue  # "we bring together talent from around the world" describes the team
        # "We hire globally" is often boilerplate, so it counts for less.
        out += [x for x in s.signals("open_to", area, 0.75 if anywhere else 0.9) if _opens(x)]
    return out


def _opens(signal: Signal) -> bool:
    return signal.verdict == "eligible"


def _place_rules(s: _Sentence) -> list[Signal]:
    """Wording that starts with the place: "Brazil residents only", "LATAM candidates"."""
    out: list[Signal] = []
    for i, p in enumerate(s.places):
        rest = s.folded[p.end :]
        if _PLACE_ONLY.match(rest):
            first = i
            while first > 0 and _FILLER.match(
                s.folded[s.places[first - 1].end : s.places[first].start]
            ):
                first -= 1
            group = s.places[first : i + 1]
            base = group[0].start
            area = evaluate_places(s.raw[base : p.end + 40], _rebase(group, base))
            out += s.signals("place_only", area, 0.95)
        elif _PLACE_PEOPLE.match(rest) and p.code != "WORLDWIDE":
            area = evaluate_places(s.raw[p.start : p.end], _rebase([p], p.start))
            out += [x for x in s.signals("people_from", area, 0.85) if _opens(x)]
    return out


def _scan_sentence(raw: str) -> list[Signal]:
    folded = fold(raw)
    places = find_places(raw)
    off_topic = len(folded) > _SHORT_SENTENCE and not _WORK_CONTEXT.search(folded)
    if off_topic or _PERK.search(folded):
        places = [p for p in places if p.code != "WORLDWIDE"]
    sentence = _Sentence(raw, folded, places)
    ignored = _IGNORE.search(folded) is not None
    signals = [] if ignored else _status_rules(sentence)
    if not places:
        return signals
    # Negated hiring first: in these sentences the other patterns would read it backwards.
    negated = _negated_hiring(sentence)
    if negated is not None:
        return signals + negated
    if ignored:
        return signals
    return signals + _area_rules(sentence) + _place_rules(sentence)


def _office_signal(sentences: list[str]) -> Signal | None:
    for sentence in sentences:
        folded = fold(sentence)
        if _IGNORE.search(folded) or _OFFICE_OPTIONAL.search(folded):
            continue
        office = _OFFICE.search(folded)
        if not office:
            continue
        places = find_places(sentence, field=True)
        if any(p.code == HOME for p in places):
            continue
        if _OFFICE_DAYS.search(folded) or any(p.kind in ("city", "state") for p in places):
            regions = tuple(sorted({p.code for p in places if p.kind != "region"}))
            return Signal("office_text", "ineligible", 0.85, regions, sentence[:MAX_EVIDENCE])
    return None


def _hint_signal(sentences: list[str]) -> Signal | None:
    score = 0.0
    evidence: tuple[float, str] | None = None
    for _name, weight, pattern in _HINTS:
        # "eor" names are case-sensitive in the original; the rest match folded text.
        hit = next((s for s in sentences if pattern.search(s) or pattern.search(fold(s))), None)
        if hit is None:
            continue
        score += weight
        if evidence is None or weight > evidence[0]:
            evidence = (weight, hit)
    if evidence is None or score < _HINT_THRESHOLD:
        return None
    return Signal("hire_abroad_hints", "eligible", 0.65, (), evidence[1][:MAX_EVIDENCE])


@dataclass(frozen=True)
class TextSignals:
    positive: tuple[Signal, ...]  # best first
    negative: tuple[Signal, ...]  # best first
    hint: Signal | None  # weak positive, used only when nothing else speaks


def scan_text(text: str, remote_type: RemoteType) -> TextSignals:
    sentences = _sentences(text)
    signals = [s for sentence in sentences for s in _scan_sentence(sentence)]
    if remote_type == "unknown" and (office := _office_signal(sentences)):
        signals.append(office)
    ranked = sorted(signals, key=lambda s: s.confidence, reverse=True)
    return TextSignals(
        positive=tuple(s for s in ranked if s.verdict == "eligible"),
        negative=tuple(s for s in ranked if s.verdict == "ineligible"),
        hint=_hint_signal(sentences),
    )
