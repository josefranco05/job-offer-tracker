"""Text helpers for deterministic checks: folding, numbers with their units, terms, tokens.

Pure functions only. ``fold`` is a copy of ``finder.eligibility.geo.fold``: the tailor may not
import ``finder`` (tailor/CLAUDE.md §3).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache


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


def squash(text: str) -> str:
    """Folded, with runs of whitespace collapsed: for "is this text in that text" comparisons."""
    return " ".join(fold(text).split())


def slug(text: str, *, sep: str = "-") -> str:
    """ASCII, filesystem-safe: ``"Acme Pagos S.A.S."`` → ``"acme-pagos-s-a-s"``."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return sep.join(re.findall(r"[A-Za-z0-9]+", ascii_text)).lower() or "untitled"


# --- Numbers ------------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class Quantity:
    """A number as a claim: ``40%`` and ``forty percent`` are equal, ``2x`` and ``2`` are not."""

    value: Decimal
    unit: str  # "%", "x", "$" or "" (a plain count)

    def __str__(self) -> str:
        number = format(self.value.normalize(), "f")
        return f"${number}" if self.unit == "$" else f"{number}{self.unit}"


_DIGITS = re.compile(r"(?<![\w.,])(?P<cur>[$€£]\s?)?(?P<num>\d(?:[\d.,]*\d)?)")
_SCALE = re.compile(
    r"\s?(?P<scale>k|K|MM|M|B|bn|thousand|million|billion|mil(?:lones|lón|lon)?)(?![^\W\d_])"
)
_UNIT = re.compile(
    r"\s?(?P<unit>%|percent(?![^\W\d_])|per\s?cent(?![^\W\d_])|por\s?ciento(?![^\W\d_])"
    r"|x(?![^\W\d_])|\u00d7|times(?![^\W\d_])|veces(?![^\W\d_])|fold(?![^\W\d_])|-fold(?![^\W\d_]))"
)
_SCALES = {
    "k": 1_000,
    "thousand": 1_000,
    "mil": 1_000,
    "m": 1_000_000,
    "mm": 1_000_000,
    "million": 1_000_000,
    "millon": 1_000_000,
    "millones": 1_000_000,
    "b": 1_000_000_000,
    "bn": 1_000_000_000,
    "billion": 1_000_000_000,
}
_PERCENT = {"%", "percent", "per cent", "por ciento", "porciento"}

_WORD_NUMBERS: dict[str, int] = {
    # English
    "zero": 0, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    # Spanish (folded, so no accents)
    "cero": 0, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
    "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14,
    "quince": 15, "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19,
    "veinte": 20, "veintiuno": 21, "veintidos": 22, "veintitres": 23, "veinticuatro": 24,
    "veinticinco": 25, "veintiseis": 26, "veintisiete": 27, "veintiocho": 28,
    "veintinueve": 29, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60,
    "setenta": 70, "ochenta": 80, "noventa": 90, "cien": 100,
}  # fmt: skip
# "ciento" is left out: it's mostly the "por ciento" of a percentage.
# DECISION: "one", "un", "una" and "uno" are numbers only before a unit or scale ("one million",
# "un 30 %" is handled by the digits). Otherwise "one of the first teams" would be flagged as an
# unsourced number in almost every CV.
_WEAK_ONES = {"one": 1, "un": 1, "una": 1, "uno": 1}
_MULTIPLIERS = {"twice": 2, "doubled": 2, "tripled": 3, "quadrupled": 4}
_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")


def _decimal(raw: str) -> Decimal | None:
    """``1,200`` → 1200, ``1.5`` and ``1,5`` → 1.5."""
    text = raw
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")
    elif re.fullmatch(r"\d+,\d{1,2}", text):
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _unit_of(raw: str | None) -> str:
    if raw is None:
        return ""
    return "%" if " ".join(raw.lower().split()) in _PERCENT else "x"


def quantities(text: str) -> list[Quantity]:
    """Every number claimed in ``text`` (English or Spanish), digits and words alike.

    Numbers glued to letters (``S3``, ``OAuth2``, ``5G``, ``2FA``) are names, not claims.
    """
    found: list[Quantity] = []
    for match in _DIGITS.finditer(text):
        value = _decimal(match["num"])
        if value is None:
            continue
        pos = match.end()
        scale = _SCALE.match(text, pos)
        if scale:
            value *= _SCALES[fold(scale["scale"])]
            pos = scale.end()
        unit_match = _UNIT.match(text, pos)
        if unit_match:
            pos = unit_match.end()
        elif pos < len(text) and text[pos].isalpha():
            continue  # "2FA", "3rd": not a quantity
        unit = "$" if match["cur"] else _unit_of(unit_match["unit"] if unit_match else None)
        found.append(Quantity(value, unit))
    found += _word_quantities(text)
    return found


def _word_quantities(text: str) -> Iterator[Quantity]:
    folded = fold(text)
    words = [(m.group(), m.end()) for m in _WORD.finditer(folded)]
    i = 0
    while i < len(words):
        word, end = words[i]
        if word in _MULTIPLIERS:
            yield Quantity(Decimal(_MULTIPLIERS[word]), "x")
        elif word == "halved":
            yield Quantity(Decimal(50), "%")
        elif word.startswith(("duplic", "triplic")):
            yield Quantity(Decimal(2 if word.startswith("duplic") else 3), "x")
        value = _word_value(word)
        weak = word in _WEAK_ONES
        if value is None and not weak:
            i += 1
            continue
        value = _WEAK_ONES[word] if weak else value
        assert value is not None
        j = i + 1
        # "twenty five", "twenty-five" (one token), "treinta y cinco"
        if j < len(words) and words[j][0] == "y" and j + 1 < len(words):
            nxt = _word_value(words[j + 1][0])
            if nxt is not None and nxt < 10 <= value:  # noqa: PLR2004
                value, end, j = value + nxt, words[j + 1][1], j + 2
        elif j < len(words) and (nxt := _word_value(words[j][0])) is not None and nxt < value:
            value, end, j = value + nxt, words[j][1], j + 1
        rest = text[end:]
        scale = _SCALE.match(rest)
        if scale and not scale["scale"].isupper():
            value *= _SCALES[fold(scale["scale"])]
            rest = rest[scale.end() :]
        unit_match = _UNIT.match(rest)
        if weak and not (unit_match or scale):
            i = j
            continue
        yield Quantity(Decimal(value), _unit_of(unit_match["unit"] if unit_match else None))
        i = j


def _word_value(word: str) -> int | None:
    if word in _WORD_NUMBERS:
        return _WORD_NUMBERS[word]
    if "-" in word:  # "twenty-five"
        parts = [_WORD_NUMBERS.get(p) for p in word.split("-")]
        if all(p is not None for p in parts):
            return sum(p for p in parts if p is not None)
    return None


# --- Terms and tokens ---------------------------------------------------------------------


@dataclass(frozen=True)
class Mention:
    start: int
    end: int
    term: str  # as listed
    key: str  # what it stands for: a skill ID, or the term itself


class TermMatcher:
    """Finds listed terms in text, longest match first, without overlaps.

    Matching ignores case and accents, except for short terms with a capital letter (``Go``,
    ``R``, ``AWS``): those must match exactly, so the verb "go" isn't the language Go.
    """

    _SHORT = 3

    def __init__(self, terms: Iterable[tuple[str, str]]) -> None:
        self._keys: dict[str, str] = {}
        exact: list[str] = []
        loose: list[str] = []
        for raw, key in terms:
            term = raw.strip()
            if not term:
                continue
            if len(term) <= self._SHORT and term != term.lower():
                self._keys.setdefault(term, key)
                exact.append(term)
            else:
                self._keys.setdefault(fold(term), key)
                loose.append(fold(term))
        self._exact = self._pattern(exact)
        self._loose = self._pattern(loose)

    @staticmethod
    def _pattern(terms: list[str]) -> re.Pattern[str] | None:
        if not terms:
            return None
        alternatives = "|".join(re.escape(t) for t in sorted(set(terms), key=len, reverse=True))
        return re.compile(rf"(?<![0-9A-Za-z])(?:{alternatives})(?![0-9A-Za-z])")

    def find(self, text: str) -> list[Mention]:
        hits: list[Mention] = []
        for pattern, haystack in ((self._exact, text), (self._loose, fold(text))):
            if pattern is None:
                continue
            for m in pattern.finditer(haystack):
                hits.append(
                    Mention(m.start(), m.end(), text[m.start() : m.end()], self._keys[m[0]])
                )
        hits.sort(key=lambda h: (h.start, -(h.end - h.start)))
        kept: list[Mention] = []
        for hit in hits:
            if kept and hit.start < kept[-1].end:
                continue  # inside a longer term: "Google Cloud" wins over "Cloud"
            kept.append(hit)
        return kept


_TOKEN = re.compile(r"[^\W\d_][^\s,;:!?()\[\]{}\"“”/]*")
_SENTENCE_END = re.compile(r"[.:;!?]\s*$")


@dataclass(frozen=True)
class Token:
    text: str  # without trailing punctuation
    start: int
    sentence_start: bool


def tokens(text: str) -> list[Token]:
    """Words, with whether each one opens a sentence (its capital letter then proves nothing)."""
    found: list[Token] = []
    for m in _TOKEN.finditer(text):
        word = m.group().rstrip(".'\u2019-")
        if not word:
            continue
        before = text[: m.start()]
        opening = not before.strip() or bool(_SENTENCE_END.search(before))
        found.append(Token(word, m.start(), opening))
    return found


def words(text: str) -> list[str]:
    """Folded words, for vocabulary sets."""
    return [fold(t.text) for t in tokens(text)]
