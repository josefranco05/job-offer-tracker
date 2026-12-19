# Job Finder — CLAUDE.md

Guide for working on the **finder** service of a personal job-search system ("reverse ATS").
Read this file fully before writing code. When something here conflicts with your defaults, this file wins.

---

## 1. Context

The owner is a senior software engineer based in **Colombia (UTC-5, no DST)** looking for **remote roles that accept candidates located in Colombia**. Target roles: senior Python / backend / data engineering / platform. English C1; has worked for US companies.

The full system will have several components (finder → scorer → CV tailor → applier → tracker). **This repo task covers only the finder**: discover job offers across the web, extract them into a normalized schema, decide whether a Colombia-based remote candidate is eligible, deduplicate, and store them.

**The guiding principle: signal over volume.** An offer the owner can't apply to is noise. It's better to store 50 eligible offers than 5,000 "remote (US only)" ones.

## 2. Scope

### In scope
- **Finding offers at companies the owner has never heard of.** This is the point of the tool. `seeds.yaml` is an optional list of favorites, never a prerequisite.
- Polling public remote-job feeds that cover many companies (Himalayas, Get on Board, We Work Remotely, Jobicy, Remote OK, Hacker News "Who is hiring?").
- Discovering ATS boards in bulk: links in offers already found, likely board slugs of companies seen in feeds and in a public directory of remote companies, and career pages that embed an ATS.
- Polling public ATS job-board APIs (Greenhouse, Lever, Ashby first, with an adapter interface for more).
- A coarse target-role filter on job titles (`config/roles.yaml`).
- A general crawler for company career pages and job boards that allow it.
- Extraction cascade: ATS adapter → JSON-LD `JobPosting` → microdata/OpenGraph → LLM fallback.
- Location eligibility classification (Colombia / LATAM / Americas / worldwide).
- Deduplication, freshness tracking (detecting offers that have closed), per-source yield stats.
- A CLI to run crawls and inspect results.

### Out of scope (do not build)
- A web UI. The CLI plus SQL is enough for now.
- Kafka, Airflow, Kubernetes, microservices. This is a **single-user modular monolith**.

## 3. Crawling rules

### Fixed (no flags to bypass these)
1. **Respect `robots.txt`** for every domain (cache it per domain with a TTL). If a URL is disallowed, skip it and log the skip.
2. **No anti-bot evasion.** Don't use proxy rotation, fingerprint spoofing, CAPTCHA solvers or stealth plugins. On a CAPTCHA, a JS/Cloudflare challenge or a login wall, mark the domain `blocked` and stop crawling it.
3. **Public pages only.** No authenticated scraping.
4. Store only job-posting data. Don't collect recruiter personal data beyond what's in the posting itself.

### Configurable (sensible defaults, owner can tune)
- **Rate limit**: default 1 request/second per domain, honor `Crawl-delay`, with per-domain overrides in `config/domains.yaml` and a global concurrency cap (default 10).
- **Retries**: on 429/503, use exponential backoff with jitter and honor `Retry-After`. Only mark the domain `blocked` after repeated failures across runs (default: 3 consecutive runs), not on the first 429.
- **User-Agent**: configurable. The default is a normal browser-like UA string plus a contact token. Changing the UA specifically to get past a block counts as evasion (rule 2).
- **Depth and page caps**: default depth 3 and 200 pages per domain per run, overridable per run via the CLI and per domain in config.
- **Blocklist**: `config/blocklist.txt`, editable by the owner. Starter entries: `linkedin.com`, `indeed.com`, `glassdoor.com`, `ziprecruiter.com`. Enforced at enqueue time and again at fetch time.

## 4. Tech stack

- Python **3.15**, managed with **uv**. Lint and format with **ruff**, type-check with **mypy** (strict on `finder/`).
- **httpx** (async) for fetching. **Playwright** for JS-rendered pages, remembered per domain (see §7.3).
- **selectolax** for HTML parsing, **extruct** for JSON-LD and microdata, **trafilatura** for main-content extraction.
- **PostgreSQL 16** through **SQLAlchemy 2.0** (async, asyncpg) with **Alembic** migrations. `docker-compose.yml` runs local Postgres with a named volume.
- **Pydantic v2** for all schemas.
- **Typer** for the CLI.
- **LLM: DeepSeek via the official `openai` SDK** (OpenAI-compatible API). Calls go through the shared top-level `llm/` package: a provider interface (`llm/base.py`) with one implementation, `llm/openai_compat.py`, configured by base URL, API key and model name, so any OpenAI-compatible provider can be swapped in. **The LLM is a fallback, never the first tool.**
- **pytest** + **pytest-asyncio**. Use **respx** for mocking HTTP. Tests must never hit the real network or a real LLM.

Keep dependencies minimal. Ask before adding anything not listed here.

## 5. Repository layout

```
finder/
  __init__.py
  config.py              # pydantic-settings; env vars prefixed FINDER_
  sources/
    base.py              # SourceAdapter protocol
    greenhouse.py
    lever.py
    ashby.py
    registry.py          # ATS fingerprinting: URL/HTML -> adapter
    boards.py            # ATS board discovery: links in offers, slug guesses, poll schedule
    directory.py         # public directory of remote companies
  feeds/                 # one module per remote-job feed, plus config.py and base.py
  crawl/
    crawler.py           # one site from start to end
    frontier.py          # Postgres-backed URL frontier (SELECT ... FOR UPDATE SKIP LOCKED)
    discovery.py         # career-page discovery, sitemaps, link following
    classify.py          # page type: posting | listing | other
  extract/
    cascade.py           # runs the shared extractors (web/extract/) in order, records method
    location.py          # a posting's location when its markup has none
  eligibility/
    rules.py             # regex/patterns, positive + negative signals
    classifier.py        # structured -> rules -> LLM; returns Eligibility
  dedupe.py
  pipeline.py            # feeds, board discovery, ATS polling
  runs.py                # config + one function per stage; `finder run`
  freshness.py           # closing offers that are gone
  stats.py               # queries behind `stats` and `explain`
llm/                     # shared by every component (top level, not part of finder)
  base.py                # LLMProvider protocol: structured(prompt, schema) -> BaseModel
  config.py              # LLMSettings, env vars prefixed FINDER_LLM_
  openai_compat.py       # DeepSeek / any OpenAI-compatible API
  schema.py              # pydantic -> strict-mode JSON schema conversion
db/                      # shared by every component (top level, not part of finder)
  config.py              # DatabaseSettings: FINDER_DATABASE_URL
  engine.py              # create_engine, session_scope
  models.py              # SQLAlchemy tables
cli/                     # command-line apps (top level): imports components, nothing imports it
  errors.py              # fail(), run_db(): shared by every command
  finder.py              # typer app: run, poll-feeds, discover-boards, poll-ats, crawl, seed, show, stats, explain
offers/                  # shared by every component (top level, not part of finder)
  roles.py               # target-role title filter
  queries.py             # query_offers(): open, eligible, recent offers
schemas/                 # shared by every component (top level, not part of finder)
  offer.py               # Offer, Eligibility, Salary (pydantic)
  posting.py             # RawPosting: a posting's fields before normalization
  normalize.py           # titles, locations, salary, remote type, URLs (pure)
web/                     # shared by every component (top level, not part of finder)
  config.py              # FetchSettings: FINDER_CONTACT_EMAIL, FINDER_RATE_LIMIT_PER_SECOND, ...
  page.py                # a fetched page and its derived views
  fetch/
    factory.py           # open_fetcher(): the one Fetcher a command uses
    fetcher.py           # httpx + robots + rate limit + retries
    browser.py           # Playwright rendering, under the fetcher's rules
    blocks.py            # recognizes challenges and login walls
    state.py             # robots and block status kept in Postgres
    domains.py           # config/domains.yaml
    robots.py
    ratelimit.py
    blocklist.py
  extract/
    structured.py        # JSON-LD, else microdata
    jsonld.py
    microdata.py         # also OpenGraph / <h1> titles
    llm.py               # trafilatura-cleaned text -> posting fields via LLM
config/
  blocklist.txt
  domains.yaml           # per-domain overrides (rate, depth, caps, js_required)
  seeds.yaml             # optional favorites: domains and ATS board slugs to always watch
  feeds.yaml             # job feeds to poll and their queries
  roles.yaml             # target job titles (include/exclude)
migrations/
tests/
  fixtures/              # saved HTML/JSON samples, real-world shaped
  ...
docker-compose.yml
pyproject.toml
```

## 6. Data model

```python
class Salary(BaseModel):
    min: float | None
    max: float | None
    currency: str | None          # ISO 4217
    period: Literal["hour", "month", "year"] | None

class Eligibility(BaseModel):
    verdict: Literal["eligible", "ineligible", "unknown"]
    confidence: float             # 0..1
    regions: list[str]            # ISO country codes or "LATAM", "AMERICAS", "WORLDWIDE", "EMEA", ...
    evidence: str | None          # exact sentence/field that decided it
    method: Literal["structured", "ats", "rules", "llm"]

class Offer(BaseModel):
    id: str                       # stable hash, see dedupe
    source_url: str
    canonical_url: str
    apply_url: str | None
    source_type: Literal["ats_api", "feed", "crawl"]
    ats: str | None               # "greenhouse", "lever", ...
    feed: str | None              # "himalayas", "remoteok", ...; the source to credit
    company: str
    company_domain: str | None
    title: str
    title_normalized: str
    seniority: str | None
    description_text: str         # plain text, cleaned
    description_html: str | None
    location_raw: str | None
    remote_type: Literal["remote", "hybrid", "onsite", "unknown"]
    employment_type: str | None   # full-time, contractor, ...
    salary: Salary | None
    date_posted: datetime | None
    first_seen: datetime
    last_seen: datetime
    status: Literal["open", "closed"]
    extraction_method: Literal["ats", "jsonld", "feed", "microdata", "llm"]
    eligibility: Eligibility
```

Database tables: `offers`, `frontier_urls`, `domains` (robots cache, block status, JS-required flag, yield stats), `companies` (domain, ATS, known eligibility for Colombia: `confirmed_yes`, `confirmed_no` or `unknown`), `ats_boards` (discovered boards, where they came from, yield, next poll), `crawl_runs`, `llm_calls` (tokens, cache hits, cost estimate, purpose).

## 7. Pipeline

```
feeds ─────────────────────────────┐
offers + directory → ATS boards ───┤
seeds → discovery → frontier → fetch → classify → extract → normalize → eligibility → dedupe → store
```

### 7.0 Job feeds and board discovery
- Feeds: structured data from sites that list many companies. Each feed links to its own page (`source_url`) and is named in `Offer.feed`, because their terms ask for credit and a link back. Personal use only: never republish feed data.
- §3 applies to feeds too. A feed whose robots.txt disallows its API is not used (Remotive).
- Titles outside `config/roles.yaml` are dropped before classification and not stored.
- Company memory is not applied to feeds: the "company" is often a recruiter.
- Board discovery: ATS links in stored offers, and likely slugs for companies seen in feeds and in the `remoteintech/remote-jobs` directory (remote companies hiring worldwide or in the Americas). A guessed slug is a candidate until its board answers. Discovered boards go to `ats_boards`, not `seeds.yaml`; the directory's company domains feed the crawler. Common Crawl is not used: its robots.txt disallows everything (§3). Boards without eligible target-role offers are polled less and less often; boards that 404 are dropped.

### 7.1 ATS adapters
Public, unauthenticated endpoints:
- Greenhouse: `https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true`
- Lever: `https://api.lever.co/v0/postings/{slug}?mode=json`
- Ashby: `https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true`

Each adapter implements `SourceAdapter.fetch_offers(slug) -> list[Offer]`. The registry also fingerprints ATS-hosted URLs and HTML (e.g. `boards.greenhouse.io/<slug>`, `jobs.lever.co/<slug>`, `jobs.ashbyhq.com/<slug>`, embedded widget scripts) so that **a crawled career page that embeds an ATS is routed to the adapter** instead of being parsed as HTML.

### 7.2 Discovery
- From a company domain, try `/careers`, `/jobs`, `/join-us`, `/careers/jobs`, then follow same-domain links whose text or href match careers patterns (English and Spanish: "careers", "jobs", "join", "trabaja con nosotros", "empleos", "vacantes").
- Read `robots.txt` → `Sitemap:` entries and `/sitemap.xml`. Enqueue job-looking URLs and use `lastmod` for change detection.
- Depth and page caps from §3.

### 7.3 Fetching
- Use conditional GET (`ETag` / `If-Modified-Since`) and store a content hash. Unchanged pages skip re-extraction.
- Escalate to Playwright when a page has no JSON-LD, no ATS fingerprint, and the cleaned text is under ~500 characters. Once confirmed, set `domains.js_required=True` and go straight to Playwright for that domain next time. Playwright pages follow the same rate limits and rules as httpx.
- Retries and blocking follow §3.

### 7.4 Classification
`posting` / `listing` / `other`. Heuristics first: JSON-LD `JobPosting` present → posting; many links to job-like URLs → listing. Use a tiny LLM call only for ambiguous pages. Listings feed the frontier; postings go to extraction.

### 7.5 Extraction cascade
Run in order and stop at the first extractor that yields a valid `Offer` with at least a title, a company and a description:
1. ATS adapter (if fingerprinted)
2. JSON-LD `JobPosting`. Handle `@graph`, arrays and malformed JSON (attempt a lenient parse).
3. Microdata / OpenGraph (partial; merge with other data where possible)
4. LLM: trafilatura-cleaned text, truncated sensibly, into the `Offer` fields via structured output (§7.9)

Always record `extraction_method`.

### 7.6 Eligibility (critical)
Classify **before** anything costly downstream. Order:
1. **Structured**: JSON-LD `jobLocationType == "TELECOMMUTE"` plus `applicantLocationRequirements`; ATS location/remote fields.
2. **Company memory**: if `companies.colombia_eligibility == confirmed_no`, mark the offer ineligible. If it's `confirmed_yes`, raise the prior toward eligible.
3. **Rules** (`eligibility/rules.py`), in English and Spanish:
   - Negative: US-only phrasing ("must be authorized to work in the US", "US citizens", "W-2", "security clearance", "must reside in <non-CO country>", "Remote - US", "Remote (Spain)"), on-site/hybrid roles outside Colombia, EU-only or UK-only.
   - Positive: "LATAM", "Latin America", "Latinoamérica", "Americas", "Colombia", "anywhere", "worldwide", "work from anywhere", "nearshore", "contractor", "EOR" / Deel / Remote.com / Oyster mentions, "EST/CST overlap".
   - Trap: "LATAM" combined with an explicit single other country ("Brazil residents only") → ineligible.
4. **LLM** only if still unknown or contradictory. It must return a verdict, a confidence, regions and the **verbatim evidence sentence**.

Ineligible offers are stored (so they aren't re-fetched or re-classified) but excluded from default queries. Unknown offers are kept at low priority.

Update `companies.colombia_eligibility` when there's high-confidence evidence.

### 7.7 Normalization and dedupe
- Normalize titles (strip "Sr."/"Senior" variants into `seniority`, remove location suffixes), locations, and salary (parse ranges, currency, period).
- `canonical_url`: strip tracking params (`utm_*`, `gh_src`, `lever-source`, etc.) and honor `<link rel=canonical>`.
- Dedupe key: canonical URL first, then a fingerprint of `(company_domain or normalized company, title_normalized, remote_type, regions)`. When merging, keep the richest record and prefer data from `ats` over `jsonld` over `feed` over `microdata` over `llm`.

### 7.8 Freshness and yield stats
- Re-poll ATS boards and re-crawl listings on schedule. An offer missing from its listing or ATS feed in 2 consecutive runs, or returning 404/410, becomes `status=closed`. Feeds only show a recent window, so absence from a feed proves nothing: feed offers are closed when their page returns 404/410 or after 45 days unseen.
- Per domain and company: offers found, eligible count, eligible rate, last eligible date. The frontier priority uses these numbers, so domains with zero eligible offers after N runs (default 5) are deprioritized.

### 7.9 LLM usage (DeepSeek, OpenAI-compatible)
- Client: `openai.AsyncOpenAI(base_url=settings.llm.base_url, api_key=settings.llm.api_key)`. The model name comes from `FINDER_LLM_MODEL`.
- **Preferred: strict-mode tool calls.** These need the Beta base URL (`https://api.deepseek.com/beta`) and `"strict": true` on every function. Strict mode requires **every property to be listed in `required`** and `additionalProperties: false`, so optional fields have to be expressed as nullable (`anyOf: [{...}, {"type": "null"}]`). `llm/schema.py` converts Pydantic models into this shape. Test it.
- **Fallback: JSON Output** with `response_format={"type": "json_object"}` (the prompt must contain the word "json" and an example of the shape). This guarantees valid JSON, not a valid schema.
- **Always validate with Pydantic.** On a validation error, retry once with the error message appended, then give up and mark the result `unknown` / skip it.
- Use a config flag `FINDER_LLM_STRICT=true|false` to choose the mode.
- **Prompt layout for cache hits**: put the long, static instructions (field definitions, eligibility rules, examples) first and identical across calls; put the variable posting text last. Log cache hit/miss tokens when the response reports them.
- Log every call in `llm_calls` with purpose (`extract`, `classify`, `eligibility`), tokens and estimated cost. `finder stats` shows the totals.
- Configurable budget: `FINDER_LLM_MAX_CALLS_PER_RUN` (default 500). When it's reached, the LLM fallback is disabled for the rest of the run and the affected pages are left as `unknown`.

## 8. CLI

```
finder run                                         # everything due: feeds, boards, crawl, freshness
finder poll-feeds [--feed himalayas]               # poll the remote-job feeds
finder discover-boards [--ats greenhouse]          # find ATS boards in bulk
finder poll-ats [--slug X --ats greenhouse]        # poll seeded and due discovered boards, or one
finder crawl [--domain example.com] [--max-pages N] [--max-depth N]
finder seed add <domain|ats:slug>
finder show [--eligible-only|--all] [--any-role] [--since 7d] [--format table|json]
finder stats                                       # yield per source, LLM usage/cost, blocked domains
finder explain <offer_id>                          # eligibility evidence + extraction method
```

`show` defaults to `eligible-only`, open offers with a target-role title.

## 9. Milestones

Each milestone ends with passing tests, ruff and mypy clean, and a short note added to `CHANGELOG.md`.

1. **Skeleton**: pyproject, docker-compose Postgres, config, DB models, Alembic baseline, CLI stub.
2. **ATS adapters**: Greenhouse, Lever, Ashby; seeds.yaml; `poll-ats`; normalization; dedupe; store.
3. **Eligibility**: structured + rules + company memory, tested on a fixture set of at least 30 real-shaped location strings and description snippets. LLM provider interface plus the OpenAI-compatible implementation and strict-schema converter, mocked in tests.
4. **Job feeds and role filter**: feed adapters, `feeds.yaml`, `roles.yaml`, `poll-feeds`.
5. **Board discovery**: ATS links in stored offers, company directory, slug guesses, `ats_boards`, yield-based polling.
6. **Crawler core**: robots, rate limit, retries, blocklist, frontier, fetcher, discovery, ATS fingerprinting on crawled pages.
7. **Extraction cascade**: JSON-LD, microdata, LLM fallback; classification.
8. **Freshness and yield stats**: closing offers, frontier prioritization, `stats`, `explain`, `run`.
9. **Playwright escalation.**

Don't start a milestone before the previous one is green.

## 10. Testing

- Every extractor and every eligibility rule has fixture-based tests. Store fixtures in `tests/fixtures/` (trimmed HTML/JSON shaped like real pages; don't commit huge files).
- Eligibility tests are table-driven: `(input, expected_verdict, expected_regions)`. Include tricky cases: "Remote (US & Canada)", "Remote – Americas", "LATAM (Brazil only)", "Anywhere in the world except…", Spanish-language postings.
- Crawler tests: robots disallow respected, blocklist enforced, rate limit honored (use a fake clock), backoff on 429, block detection after repeated failures.
- LLM tests: the strict-schema converter (optional fields → required + nullable, `additionalProperties: false`), Pydantic validation and retry, budget cutoff. Mock the client; no real calls.

## 11. Conventions

- Async throughout the I/O path. Pure functions for parsing, normalization and rules (easy to test).
- Structured logging (stdlib `logging` with JSON formatter). Every skip, block, retry and LLM call is logged with a reason.
- Secrets and settings only via env vars, never committed (`.env` is in `.gitignore`):
  - `FINDER_DATABASE_URL`
  - `FINDER_LLM_BASE_URL` (default `https://api.deepseek.com/beta`)
  - `FINDER_LLM_API_KEY`
  - `FINDER_LLM_MODEL`
  - `FINDER_LLM_STRICT` (default `true`)
  - `FINDER_LLM_MAX_CALLS_PER_RUN` (default `500`)
  - `FINDER_CONTACT_EMAIL`
  - `FINDER_USER_AGENT` (optional override)
- Provide a `.env.example` with every variable and no real values.
- Small, focused commits. Don't refactor unrelated code.
- If a requirement is ambiguous, prefer the option that **reduces noise** (fewer, more eligible offers) and leave a `# DECISION:` comment explaining it.
