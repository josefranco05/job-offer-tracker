"""Hacker News "Ask HN: Who is hiring?" (monthly), through the Algolia search API.

Each top-level comment is a posting. By convention its first line is
``Company | Role | Location | REMOTE (where) | ...``, in any order after the company. Comments that
don't follow it (replies, people looking for work) are skipped. Comment authors aren't stored.
"""

from __future__ import annotations

import html
import re
from typing import Any, ClassVar

from finder.eligibility.geo import find_places
from finder.feeds.base import BaseFeed
from finder.sources.base import SourceError
from schemas.normalize import html_to_text, parse_datetime
from schemas.offer import Offer
from schemas.posting import RawPosting

API = "https://hn.algolia.com/api/v1/search_by_date"
STORIES = f"{API}?tags=story,author_whoishiring&hitsPerPage=10"
COMMENTS = f"{API}?tags=comment,story_{{story}}&hitsPerPage=1000"
ITEM = "https://news.ycombinator.com/item?id={id}"

_STORY_TITLE = re.compile(r"^Ask HN: Who is hiring\?", re.I)
_ROLE = re.compile(
    r"\b(engineers?|engineering|developers?|architects?|scientists?|devops|sre|programmers?|"
    r"analysts?|designers?|managers?|leads?|cto|head of|founding|full[\s-]?stack|back[\s-]?end)\b",
    re.I,
)
_REMOTE = re.compile(r"\bremote\b", re.I)
_WORKPLACE = re.compile(r"\b(remote|hybrid|on-?\s?site)\b", re.I)
_LINK = re.compile(r"""href="(https?:[^"]+)""", re.I)
_MIN_PARTS = 3


def parse_comment(comment: dict[str, Any]) -> RawPosting | None:
    # Paragraphs are separated by an unclosed <p>.
    markup = str(comment.get("comment_text") or "").replace("<p>", "</p><p>")
    text = html_to_text(markup)
    header = text.split("\n", 1)[0]
    parts = [p.strip() for p in header.split("|") if p.strip()]
    if len(parts) < _MIN_PARTS:
        return None
    company, rest = parts[0], parts[1:]
    title = next((p for p in rest if _ROLE.search(p) and "http" not in p), None)
    if title is None:
        return None
    places = [
        p
        for p in rest
        if p is not title
        and "http" not in p
        and (_WORKPLACE.search(p) or find_places(p, field=True))
    ]
    link = _LINK.search(html.unescape(markup))
    url = ITEM.format(id=comment["objectID"])
    return RawPosting(
        url=url,
        title=title,
        company=company,
        description_html=markup,
        description_text=text,
        apply_url=link.group(1) if link else url,
        location_raw=" | ".join(places) or None,
        # "HYBRID (Berlin) or REMOTE (US)": the remote option is the one that matters here.
        remote_hint="remote" if _REMOTE.search(header) else None,
        date_posted=parse_datetime(comment.get("created_at")),
    )


class HackerNewsFeed(BaseFeed):
    name: ClassVar[str] = "hackernews"

    async def fetch_offers(self) -> list[Offer]:
        stories = self._records(STORIES, await self._get_json("", STORIES), lambda p: p["hits"])
        story = next((s for s in stories if _STORY_TITLE.match(str(s.get("title")))), None)
        if story is None:
            raise SourceError(self.name, "", "no_hiring_thread")
        story_id = str(story["objectID"])

        def top_level(payload: Any) -> list[Any]:
            return [c for c in payload["hits"] if str(c.get("parent_id")) == story_id]

        return await self._collect([COMMENTS.format(story=story_id)], top_level, parse_comment)
