"""Crawls company sites for job postings (CLAUDE.md §7.2-§7.5).

One site = one worker, one page at a time: discovery → fetch → classify → extract. The run ends with
the same steps as any other source: role filter → eligibility → dedupe → store.

The cheapest good outcome is a career page that embeds a supported ATS: the board is handed to
``poll-ats`` and the crawl of that site stops.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from db.engine import session_scope
from db.models import Domain, FrontierUrl, OfferRow
from finder.crawl import frontier
from finder.crawl.classify import PageType, classify_page, classify_with_llm
from finder.crawl.discovery import (
    CAREER_PATHS,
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
from finder.crawl.frontier import FoundUrl, Outcome
from finder.dedupe import dedupe_batch
from finder.eligibility.classifier import CompanyMemory, classify_offers
from finder.extract.cascade import Extracted, Site, extract_page
from finder.pipeline import BoardResult, LLMFactory, PollReport, Run, open_run
from finder.roles import RoleFilter
from finder.seeds import AtsName
from finder.sources.boards import BoardLead, add_boards, add_sites
from finder.sources.directory import DirectoryCompany
from finder.sources.registry import find_boards, fingerprint_url
from finder.store import (
    close_offers_at,
    ensure_company,
    load_company_memory,
    load_llm_verdicts,
    mark_missing,
    record_yield,
    remember_company,
    touch_offers,
    upsert_offers,
)
from schemas.normalize import canonicalize_url, normalize_domain
from schemas.offer import Offer
from web.extract.microdata import page_title
from web.extract.structured import structured_postings
from web.fetch.blocklist import Blocklist
from web.fetch.blocks import detect_login_wall
from web.fetch.fetcher import BlockedError, Fetcher, FetchError, SkippedError
from web.page import Page

log = logging.getLogger(__name__)

# How soon each kind of page is fetched again.
DAILY = timedelta(hours=20)  # listings: that's where new and closed jobs show
POSTING_INTERVAL = timedelta(days=3)
OTHER_INTERVAL = timedelta(days=14)
GONE_INTERVAL = timedelta(days=30)
SITE_INTERVAL = timedelta(days=3)  # sites without eligible offers; doubles each run
MAX_SITE_INTERVAL = timedelta(days=30)

MAX_SITEMAPS = 5
MAX_SITEMAP_URLS = 500
MIN_TEXT_CHARS = 500  # less than this and no data: probably rendered by JavaScript

PRIORITY = {"careers_page": 100.0, "guess": 90.0, "home": 80.0, "posting": 70.0, "career": 60.0}
GUESS = "guess"

# Other ATSs seen on career pages. They have no adapter; counting them shows which to add next.
_OTHER_ATS = re.compile(
    r"(?:[\w-]+\.)*(workable|smartrecruiters|teamtailor|recruitee|bamboohr|myworkdayjobs|breezy|"
    r"personio|jobvite|icims|rippling|jazzhr|applytojob|pinpointhq|factorialhr)\.(?:com|hr|de|io)/",
    re.IGNORECASE,
)


class Renderer(Protocol):
    async def render(self, url: str) -> str:
        """HTML of the page after its scripts ran. Raises ``FetchError``."""
        ...


@dataclass(frozen=True)
class SiteJob:
    """A site to crawl and its limits."""

    domain: str
    max_pages: int
    max_depth: int
    favorite: bool = False  # from seeds.yaml: every role is kept, and failures are errors
    company: str | None = None
    careers_url: str | None = None
    js_required: bool = False
    recrawl: bool = False  # asked for by name: don't wait until its pages are due


async def crawl_sites(
    engine: AsyncEngine,
    fetcher: Fetcher,
    sites: Sequence[SiteJob],
    *,
    roles: RoleFilter,
    blocklist: Blocklist,
    renderer: Renderer | None = None,
    max_concurrency: int = 10,
    clock: Callable[[], datetime] | None = None,
    params: dict[str, Any] | None = None,
    llm_factory: LLMFactory | None = None,
) -> PollReport:
    """Crawl several sites at once, each within its own limits."""

    async def one(site: SiteJob, run: Run) -> BoardResult:
        async with run.semaphore:
            return await SiteCrawler(
                engine, fetcher, run, site, roles=roles, blocklist=blocklist, renderer=renderer
            ).crawl()

    async with open_run(
        engine,
        fetcher,
        kind="crawl",
        max_concurrency=max_concurrency,
        clock=clock,
        params=params,
        llm_factory=llm_factory,
    ) as run:
        run.report.boards = list(await asyncio.gather(*(one(site, run) for site in sites)))
        notes = Counter(b.note.split(" ")[0] for b in run.report.boards if b.note)
        run.results = {"notes": dict(notes)}
    return run.report


class SiteCrawler:
    def __init__(
        self,
        engine: AsyncEngine,
        fetcher: Fetcher,
        run: Run,
        site: SiteJob,
        *,
        roles: RoleFilter,
        blocklist: Blocklist,
        renderer: Renderer | None = None,
    ) -> None:
        self._engine = engine
        self._fetcher = fetcher
        self._run = run
        self._site = site
        self._identity = Site(site.domain, site.company)
        self._careers_url = canonicalize_url(site.careers_url) if site.careers_url else None
        self._roles = roles
        self._blocklist = blocklist
        self._renderer = renderer
        self._js_required = site.js_required

        self._result = BoardResult(ats="site", slug=site.domain)
        self._extracted: list[Extracted] = []
        self._boards: list[tuple[AtsName, str]] = []
        self._other_ats: Counter[str] = Counter()
        self._listed: set[str] = set()  # every posting URL some listing or sitemap still links
        self._link_text: dict[str, str] = {}  # of posting links, as "Data Engineer Remote, LATAM"
        self._listings = 0  # listings read without trouble
        self._failures = 0
        self._answered = 0
        self._stop = False

    # --- The crawl ------------------------------------------------------------------------

    async def crawl(self) -> BoardResult:
        result, domain = self._result, self._site.domain
        try:
            await self._prepare()
            complete = False
            try:
                complete = await self._visit_pages()
            finally:
                # Pages already marked as done must not lose their offers, whatever happened.
                await self._store()
            if complete:
                await self._close_unlisted()
            await self._schedule()
        except Exception as exc:
            log.exception("crawl failed", extra={"site": domain})
            result.error = f"crawl_failed: {type(exc).__name__}"
        if not self._answered and not result.error:
            if self._site.favorite:
                result.error = result.note or "no_page_answered"
            result.note = result.note or "unreachable"
        log.info(
            "site crawled",
            extra={
                "site": domain,
                "pages": result.pages,
                "found": result.found,
                "eligible": result.eligible,
                "closed": result.closed,
                "note": result.note,
            },
        )
        return result

    async def _prepare(self) -> None:
        """Register the site and fill the frontier: career page, usual paths, homepage, sitemap."""
        domain, now = self._site.domain, self._run.now()
        async with session_scope(self._engine) as session:
            if await session.get(Domain, domain) is None:
                session.add(Domain(domain=domain))
                await session.flush()
            await frontier.requeue_due(session, domain, now=now, everything=self._site.recrawl)
        home = f"https://{domain}"
        found = [
            FoundUrl(canonicalize_url(home + path), 0, PRIORITY["guess"] - i, GUESS)
            for i, path in enumerate(CAREER_PATHS)
        ]
        found.append(FoundUrl(canonicalize_url(home), 0, PRIORITY["home"]))
        if self._careers_url:
            found.append(FoundUrl(self._careers_url, 0, PRIORITY["careers_page"]))
        await self._enqueue(found + await self._read_sitemaps(home))

    async def _enqueue(self, found: list[FoundUrl]) -> None:
        async with session_scope(self._engine) as session:
            await frontier.enqueue(
                session,
                self._site.domain,
                found,
                blocklist=self._blocklist,
                now=self._run.now(),
            )

    async def _read_sitemaps(self, home: str) -> list[FoundUrl]:
        try:
            declared = (await self._fetcher.check(f"{home}/")).sitemaps
        except SkippedError:
            return []
        queue = rank_sitemaps([*declared, f"{home}/sitemap.xml"])
        found: list[FoundUrl] = []
        seen: set[str] = set()
        while queue and len(seen) < MAX_SITEMAPS and len(found) < MAX_SITEMAP_URLS:
            url = queue.pop(0)
            if url in seen or not same_site(url, self._site.domain):
                continue
            seen.add(url)
            self._result.pages += 1
            try:
                resp = await self._fetcher.get(url)
            except FetchError as exc:
                log.info("skip", extra={"reason": exc.reason, "url": url})
                continue
            if resp.status_code != httpx.codes.OK:
                continue  # many sites have none
            sitemap = await asyncio.to_thread(parse_sitemap, resp.content)
            queue = rank_sitemaps([*queue, *sitemap.children])
            found += self._sitemap_links(url, sitemap.urls)
        return found[:MAX_SITEMAP_URLS]

    def _sitemap_links(
        self, sitemap_url: str, urls: list[tuple[str, datetime | None]]
    ) -> list[FoundUrl]:
        found: list[FoundUrl] = []
        for location, lastmod in urls:
            url = canonicalize_url(location)
            if not same_site(url, self._site.domain):
                continue
            kind = link_kind(url, "")
            if kind is None:
                continue
            if kind == "posting":
                self._listed.add(url)
            if worth_fetching(Link(url, "", kind), self._roles):
                found.append(FoundUrl(url, 1, PRIORITY[kind] - 5, sitemap_url, lastmod))
        return found

    async def _visit_pages(self) -> bool:
        """Work through the frontier. True if it ended because nothing was left."""
        site = self._site
        while not self._stop and self._result.pages < site.max_pages:
            async with session_scope(self._engine) as session:
                row = await frontier.claim(
                    session,
                    site.domain,
                    now=self._run.now(),
                    run_id=self._run.id,
                    max_depth=site.max_depth,
                )
            if row is None:
                return True
            try:
                outcome = await self._visit(row)
            except Exception as exc:
                # One odd page must not cost the rest of the site.
                log.exception("page failed", extra={"url": row.url})
                self._failures += 1
                outcome = Outcome("failed", DAILY, f"error:{type(exc).__name__}")
            if outcome.status != "done":
                log.info("skip", extra={"reason": outcome.reason, "url": row.url})
            async with session_scope(self._engine) as session:
                await frontier.finish(session, row.id, outcome, now=self._run.now())
        if not self._stop:
            log.info("skip", extra={"reason": "page_cap", "site": site.domain})
        return False

    # --- One page -------------------------------------------------------------------------

    async def _visit(self, row: FrontierUrl) -> Outcome:
        if row.discovered_from == GUESS and self._listings:
            return Outcome("skipped", GONE_INTERVAL, "career_page_known")
        self._result.pages += 1
        try:
            if self._js_required and self._renderer is not None:
                html = await self._renderer.render(row.url)  # straight to the browser
                self._answered += 1
                outcome = await self._read(row, Page(row.url, html), rendered=True)
                outcome.http_status = httpx.codes.OK
                return outcome
            resp = await self._fetcher.get(row.url, headers=_request_headers(row))
            if (wall := detect_login_wall(row.url, resp)) is not None:
                raise self._fetcher.block(row.url, wall)
        except FetchError as exc:
            return await self._failed(row, exc)
        self._answered += 1
        early = await self._without_content(row, resp)
        if early is not None:
            return early
        outcome = await self._read(row, Page(str(resp.url), resp.text))
        outcome.http_status = resp.status_code
        # A page with a validThrough is read in full each time: it can expire without changing.
        outcome.etag = "" if outcome.dated else resp.headers.get("etag", "")
        outcome.last_modified = "" if outcome.dated else resp.headers.get("last-modified", "")
        return outcome

    async def _failed(self, row: FrontierUrl, exc: FetchError) -> Outcome:
        if exc.status in (httpx.codes.NOT_FOUND, httpx.codes.GONE):
            self._answered += 1
            return await self._gone(row, exc.status)
        if isinstance(exc, SkippedError):
            return Outcome("skipped", GONE_INTERVAL, exc.reason)
        self._failures += 1
        if isinstance(exc, BlockedError):
            self._stop = True
            self._result.note = f"blocked ({exc.reason})"
        return Outcome("failed", DAILY, exc.reason, http_status=exc.status)

    async def _gone(self, row: FrontierUrl, status: int) -> Outcome:
        async with session_scope(self._engine) as session:
            self._result.closed += await close_offers_at(
                session, row.url, now=self._run.now(), reason=f"http_{status}"
            )
        return Outcome("failed", GONE_INTERVAL, "gone", http_status=status)

    async def _without_content(self, row: FrontierUrl, resp: httpx.Response) -> Outcome | None:
        """Outcome of a response with nothing to read, else ``None``."""
        status, url = resp.status_code, str(resp.url)
        outcome: Outcome | None = None
        if status == httpx.codes.NOT_MODIFIED:
            outcome = await self._unchanged(row)
        elif status in (httpx.codes.NOT_FOUND, httpx.codes.GONE):
            outcome = await self._gone(row, status)
        elif status != httpx.codes.OK:
            self._failures += 1
            outcome = Outcome("failed", DAILY, "http_error")
        elif (board := fingerprint_url(url)) is not None:
            outcome = self._use_boards([board])
        elif not same_site(url, self._site.domain):
            outcome = Outcome("skipped", GONE_INTERVAL, "offsite_redirect")
            self._other_ats.update(m.lower() for m in _OTHER_ATS.findall(f"{url}/"))
            if urlsplit(row.url).path == "/" and urlsplit(url).path in ("", "/"):
                await self._moved(normalize_domain(url))
        elif "html" not in resp.headers.get("content-type", "text/html").lower():
            outcome = Outcome("skipped", GONE_INTERVAL, "not_html")
        if outcome is not None:
            outcome.http_status = status
        return outcome

    async def _moved(self, domain: str | None) -> None:
        """The homepage redirects to another domain, i.e. the company was renamed or bought: crawl
        it under its new address from now on."""
        if domain is None or self._blocklist.is_blocked(domain):
            return
        self._stop = True
        self._result.note = f"moved to {domain}"
        async with session_scope(self._engine) as session:
            await add_sites(
                session,
                [DirectoryCompany(self._site.company or domain, domain, None)],
                now=self._run.now(),
            )

    async def _unchanged(self, row: FrontierUrl) -> Outcome:
        async with session_scope(self._engine) as session:
            await touch_offers(session, row.url, run_id=self._run.id, now=self._run.now())
        return Outcome("done", POSTING_INTERVAL, "unchanged")

    def _use_boards(self, boards: list[tuple[AtsName, str]]) -> Outcome:
        """The site's jobs live on a supported ATS: leave them to its adapter."""
        self._boards = boards[:2]
        self._stop = True
        names = ", ".join(f"{ats}:{slug}" for ats, slug in self._boards)
        self._result.note = f"uses {names}"
        return Outcome("done", GONE_INTERVAL, f"ats:{names}", page_type="listing")

    async def _read(self, row: FrontierUrl, page: Page, *, rendered: bool = False) -> Outcome:
        """Classify a page, then extract it or follow its links."""
        is_career = row.url == self._careers_url or is_career_url(page.url)
        if is_career:
            boards = find_boards(page.html)
            if boards:
                return self._use_boards([board for board, _ in boards.most_common()])
            self._other_ats.update(m.lower() for m in _OTHER_ATS.findall(page.html))

        method, postings = await asyncio.to_thread(structured_postings, page)
        # The markup counts too, and so does its validThrough having passed in the meantime.
        expired = [p.expired(self._run.now()) for p in postings]
        content = f"{page.visible_text}\n{postings}\n{expired}"
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        dated = any(p.valid_through is not None for p in postings)
        if row.page_type == "posting" and row.content_hash == digest:
            return dataclasses.replace(await self._unchanged(row), dated=dated)

        links = extract_links(page, self._site.domain)
        if not rendered and not postings and self._needs_browser(page, links, is_career):
            browser_page = await self._render(page)
            if browser_page is not None:
                return await self._read(row, browser_page, rendered=True)

        title = page_title(page, self._site.company)
        kind = classify_page(
            page,
            links,
            postings=len(postings),
            target_title=title is not None and self._roles.matches(title),
        )
        if kind is None:
            kind = await classify_with_llm(page, self._run.llm)
        if kind == "posting" or postings:
            self._extracted += await extract_page(
                page,
                self._identity,
                requested_url=row.url,
                link_text=self._link_text.get(row.url),
                method=method,
                postings=postings,
                is_posting=kind == "posting",
                now=self._run.now(),
                llm=self._run.llm,
            )
        await self._follow(row, links, kind, is_career=is_career)
        interval = {"posting": POSTING_INTERVAL, "listing": DAILY, "other": OTHER_INTERVAL}[kind]
        if is_career and kind == "other":
            interval = DAILY  # an empty careers page today may have openings tomorrow
        return Outcome("done", interval, page_type=kind, content_hash=digest, dated=dated)

    async def _follow(
        self, row: FrontierUrl, links: list[Link], kind: PageType, *, is_career: bool
    ) -> None:
        if kind == "listing":
            self._listings += 1
        if kind != "posting":
            self._link_text |= {link.url: link.text for link in links if link.kind == "posting"}
            self._listed.update(link.url for link in links if link.kind == "posting")
        if row.depth >= self._site.max_depth:
            return
        # From ordinary pages (the homepage) only career pages are followed.
        links = [x for x in links if x.kind == "career" or is_career or kind == "listing"]
        wanted = [x for x in links if worth_fetching(x, self._roles)]
        others = {x.url for x in links} - {x.url for x in wanted}
        await self._enqueue(
            [
                FoundUrl(x.url, row.depth + 1, PRIORITY[x.kind] - 5 * row.depth, row.url)
                for x in wanted
            ]
        )
        if others:
            async with session_scope(self._engine) as session:
                await frontier.drop(session, others, now=self._run.now())

    # --- JavaScript pages -----------------------------------------------------------------

    def _needs_browser(self, page: Page, links: list[Link], is_career: bool) -> bool:
        """§7.3: no structured data, no ATS and hardly any text, on a page that should have jobs."""
        if self._renderer is None or not (is_career or is_posting_url(page.url)):
            return False
        if any(link.kind == "posting" for link in links):
            return False
        return len(page.main_text) < MIN_TEXT_CHARS

    async def _render(self, page: Page) -> Page | None:
        """The page as the browser sees it, if that adds anything."""
        assert self._renderer is not None
        self._result.pages += 1
        try:
            rendered = Page(page.url, await self._renderer.render(page.url))
        except FetchError as exc:
            log.info("skip", extra={"reason": f"render:{exc.reason}", "url": page.url})
            return None
        gained = (
            bool(find_boards(rendered.html))
            or any(link.kind == "posting" for link in extract_links(rendered, self._site.domain))
            or len(rendered.main_text) >= MIN_TEXT_CHARS
        )
        if not gained:
            return None
        if not self._js_required:
            self._js_required = True
            log.info("js required", extra={"site": self._site.domain, "url": page.url})
            async with session_scope(self._engine) as session:
                site = await session.get(Domain, self._site.domain)
                if site is not None:
                    site.js_required = True
        return rendered

    # --- Results --------------------------------------------------------------------------

    async def _store(self) -> None:
        now, domain = self._run.now(), self._site.domain
        leads = [
            BoardLead(ats, slug, "crawl", company=self._site.company, found_in=domain)
            for ats, slug in self._boards
        ]
        current = {e.offer.canonical_url: e for e in self._extracted if not e.expired}
        offers = [e.offer for e in current.values()]
        kept = [o for o in offers if self._site.favorite or self._roles.matches(o.title)]
        self._result.off_role = len(offers) - len(kept)
        offers, memory = await self._classify(kept, current)
        async with self._run.write_lock, session_scope(self._engine) as session:
            if leads:
                await add_boards(session, leads, now=now)
            for e in self._extracted:
                if e.expired:
                    self._result.closed += await close_offers_at(
                        session, e.offer.source_url, now=now, reason="valid_through_passed"
                    )
            if not offers:
                return
            company_id = None
            if any(o.company_domain == domain for o in offers):
                company = await ensure_company(session, name=self._identity.label, domain=domain)
                remember_company(company, memory, now=now)
                company_id = company.id
            stored = await upsert_offers(
                session,
                offers,
                now=now,
                run_id=self._run.id,
                company_id=company_id,
                source_key=domain,
            )
        self._result.new, self._result.updated = stored.new, stored.updated
        self._result.found = len(offers)
        self._result.eligible = sum(o.eligibility.verdict == "eligible" for o in offers)
        self._result.unknown = sum(o.eligibility.verdict == "unknown" for o in offers)

    async def _classify(
        self, offers: list[Offer], extracted: dict[str, Extracted]
    ) -> tuple[list[Offer], CompanyMemory]:
        # A job board lists many companies: what one posting says isn't true of the others.
        own = all(o.company_domain == self._site.domain for o in offers)
        memory = CompanyMemory()
        async with session_scope(self._engine) as session:
            if own:
                memory = await load_company_memory(session, domain=self._site.domain)
            known = await load_llm_verdicts(session, offers)
        offers, memory = await classify_offers(
            offers,
            memory=memory,
            llm=self._run.llm,
            known=known,
            learn=own,
            structured={u: e.location for u, e in extracted.items() if e.location is not None},
        )
        return dedupe_batch(offers), memory

    async def _close_unlisted(self) -> None:
        """Only after reading every listing without errors is an unlisted offer really missing."""
        if self._failures or not self._listings:
            return
        async with self._run.write_lock, session_scope(self._engine) as session:
            self._result.closed += await mark_missing(
                session,
                self._site.domain,
                listed_urls=self._listed,
                run_id=self._run.id,
                now=self._run.now(),
            )

    async def _schedule(self) -> None:
        """Record the site's yield and decide when to come back (§7.8)."""
        now, favorite = self._run.now(), self._site.favorite
        if self._other_ats and not self._result.note and not self._result.found:
            self._result.note = f"unsupported-ats: {self._other_ats.most_common(1)[0][0]}"
        async with session_scope(self._engine) as session:
            site = await session.get(Domain, self._site.domain)
            if site is None:
                return
            found, eligible = await self._open_offers(session)
            record_yield(site, found=found, eligible=eligible, now=now)
            site.runs_without_eligible = 0 if eligible else (site.runs_without_eligible or 0) + 1
            site.last_crawled_at = now
            delay = site_delay(site.runs_without_eligible, favorite=favorite)
            elsewhere = self._boards or (self._result.note or "").startswith("moved")
            site.next_crawl_at = now + (MAX_SITE_INTERVAL if elsewhere else delay)

    async def _open_offers(self, session: AsyncSession) -> tuple[int, int]:
        """Target-role offers the site has open, and how many are eligible."""
        rows = await session.execute(
            select(OfferRow.title, OfferRow.eligibility_verdict).where(
                OfferRow.source_key == self._site.domain, OfferRow.status == "open"
            )
        )
        verdicts = [verdict for title, verdict in rows if self._roles.matches(title)]
        return len(verdicts), verdicts.count("eligible")


def _request_headers(row: FrontierUrl) -> dict[str, str]:
    headers = {"Accept": "text/html,application/xhtml+xml"}
    if row.page_type == "posting":  # listings are always read: they say which jobs remain
        if row.etag:
            headers["If-None-Match"] = row.etag
        if row.last_modified:
            headers["If-Modified-Since"] = row.last_modified
    return headers


def site_delay(runs_without_eligible: int, *, favorite: bool = False) -> timedelta:
    """Daily for favorites and sites with eligible offers; then 3, 6, 12… days, up to 30."""
    if favorite or runs_without_eligible == 0:
        return DAILY
    doubled: timedelta = SITE_INTERVAL * 2 ** min(runs_without_eligible - 1, 10)
    return min(doubled, MAX_SITE_INTERVAL)
