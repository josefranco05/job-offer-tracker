"""Offer identity and deduplication (CLAUDE.md §7.7).

- ``offer_id``: stable hash of the canonical URL.
- ``fingerprint``: secondary key over ``(company_domain or normalized company, title_normalized,
  remote_type, regions)``, so the same job reached through different URLs collapses into one.
- ``merge``: keeps the richest record, preferring ``ats`` over ``jsonld`` over ``feed`` over
  ``microdata`` over ``llm`` data.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from finder.models.offer import Eligibility, Offer
from finder.normalize import clean_whitespace, normalize_company

# Lower is better.
# Feeds are structured but second-hand, so the company's own page (JSON-LD) beats them.
METHOD_RANK = {"ats": 0, "jsonld": 1, "feed": 2, "microdata": 3, "llm": 4}

# Fields never filled from the secondary record: identity and lifecycle are handled explicitly.
_IDENTITY_FIELDS = frozenset({"id", "canonical_url", "first_seen", "last_seen", "status"})


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def offer_id(canonical_url: str) -> str:
    """16 hex chars: short enough for ``finder explain <id>``, ample for one user's offers."""
    return _sha256(canonical_url)[:16]


def fingerprint(offer: Offer) -> str:
    """Secondary dedupe key.

    DECISION: whenever eligibility yields no regions, the normalized ``location_raw`` stands in
    for them. Otherwise "Senior Engineer - US" and "Senior
    Engineer - LATAM" at the same company would collapse into one record, and the eligible one
    could be lost.
    """
    company = offer.company_domain or normalize_company(offer.company)
    regions = sorted({r.upper() for r in offer.eligibility.regions})
    where = ",".join(regions) if regions else clean_whitespace(offer.location_raw or "").lower()
    key = "\x1f".join([company, offer.title_normalized, offer.remote_type, where])
    return _sha256(key)


def _is_unclassified(eligibility: Eligibility) -> bool:
    """The adapters' placeholder, i.e. the eligibility stage hasn't run on this record."""
    return (
        eligibility.verdict == "unknown"
        and eligibility.method == "ats"
        and eligibility.evidence is None
    )


def _is_empty(value: Any) -> bool:
    return value is None or value in ("", [])


def merge(a: Offer, b: Offer) -> Offer:
    """Merge two records of the same job.

    The record from the better extraction method is primary; on a tie ``b`` (the newer record) is,
    so a re-poll refreshes edited postings. When the two are different sources of the job, empty
    fields are filled from the other. A known eligibility verdict beats ``unknown``.
    ``id``/``canonical_url`` come from ``a`` (the already-stored record when merging into the DB);
    the seen window spans both.

    DECISION: the same URL from the same kind of source is a re-poll, i.e. a full refresh: the
    newer record is taken as is, so a field the posting dropped (e.g. its salary) is dropped
    here too instead of surviving from the old record. The same goes for its eligibility, once
    classified: an edit from "Remote - LATAM" to "Remote" must not stay eligible.
    """
    if METHOD_RANK[b.extraction_method] <= METHOD_RANK[a.extraction_method]:
        primary, secondary = b, a
    else:
        primary, secondary = a, b
    refresh = a.canonical_url == b.canonical_url and a.extraction_method == b.extraction_method
    update: dict[str, Any] = {}
    if not refresh:
        for name in Offer.model_fields:
            if name in _IDENTITY_FIELDS:
                continue
            if _is_empty(getattr(primary, name)) and not _is_empty(getattr(secondary, name)):
                update[name] = getattr(secondary, name)
        if len(secondary.description_text) > 2 * len(primary.description_text):
            update["description_text"] = secondary.description_text
            update["description_html"] = secondary.description_html or primary.description_html
    known_beats_unknown = (
        primary.eligibility.verdict == "unknown" and secondary.eligibility.verdict != "unknown"
    )
    if known_beats_unknown and (not refresh or _is_unclassified(primary.eligibility)):
        update["eligibility"] = secondary.eligibility
    update |= {
        "id": a.id,
        "canonical_url": a.canonical_url,
        "first_seen": min(a.first_seen, b.first_seen),
        "last_seen": max(a.last_seen, b.last_seen),
        "status": "open" if "open" in (a.status, b.status) else "closed",
    }
    return primary.model_copy(update=update)


_VERDICT_RANK = {"eligible": 0, "unknown": 1, "ineligible": 2}


def collapse_clones(offers: Iterable[Offer]) -> list[Offer]:
    """One record per role that a company posts once per city or country.

    DECISION: same company, title and description text means the same role, and the copy that
    counts is the one the owner can apply to. The rest would only be noise. Undecided copies are
    all kept while none is eligible: their places may differ in what matters. Ties are broken by
    URL, so every run keeps the same copy.
    """
    groups: dict[tuple[str, str, str], list[Offer]] = {}
    for offer in offers:
        company = offer.company_domain or normalize_company(offer.company)
        key = (company, offer.title_normalized, offer.description_text)
        groups.setdefault(key, []).append(offer)
    out: list[Offer] = []
    for copies in groups.values():
        best = min(
            copies,
            key=lambda o: (
                _VERDICT_RANK[o.eligibility.verdict],
                -o.eligibility.confidence,
                o.canonical_url,
            ),
        )
        undecided = best.eligibility.verdict == "unknown"
        out += [o for o in copies if o.eligibility.verdict == "unknown"] if undecided else [best]
    return out


def dedupe_batch(offers: Iterable[Offer]) -> list[Offer]:
    """Collapse duplicates within one batch, by canonical URL, then by fingerprint.

    What is left of a role posted once per place is collapsed too.
    """
    by_url: dict[str, Offer] = {}
    for offer in offers:
        existing = by_url.get(offer.canonical_url)
        by_url[offer.canonical_url] = merge(existing, offer) if existing else offer
    by_fp: dict[str, Offer] = {}
    for offer in by_url.values():
        fp = fingerprint(offer)
        existing = by_fp.get(fp)
        by_fp[fp] = merge(existing, offer) if existing else offer
    return collapse_clones(by_fp.values())
