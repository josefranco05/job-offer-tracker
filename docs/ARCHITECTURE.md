# Architecture & quick up to speed

The **finder** is the first component of a personal "reverse ATS": it discovers remote job
offers, normalizes them into one schema, decides whether a Colombia-based remote candidate can
apply, deduplicates them and stores them in Postgres.

Guiding principle: **signal over volume**. An offer the owner can't apply to is noise; when in
doubt, choose the option that yields fewer, more eligible offers.

> The rules (crawling policy, stack, milestones) live in [CLAUDE.md](CLAUDE.md). This file
> explains how the code fits together *today* and how to work with it.

---

## 1. Status at a glance

All nine milestones of [CLAUDE.md](CLAUDE.md) §9 are implemented; [CHANGELOG.md](CHANGELOG.md) says
what each one added. **`finder run`** does everything that is due, and **`finder show`** lists the
eligible offers. No company names are needed beforehand: `seeds.yaml` only holds favorites.

| Source | What it gives |
|---|---|
| Job feeds | Most of the offers at unknown companies, already marked as remote |
| ATS boards | Complete, structured job lists. Boards are found from feed offers, a public directory of remote companies and career pages |
| Company sites | Few offers of their own; mainly they reveal which ATS a company uses |

The LLM step is written and tested against a fake, but has not yet run against the real DeepSeek
API. It stays off until `FINDER_LLM_API_KEY` and `FINDER_LLM_MODEL` are set.

---

## 2. Architecture

### 2.1 Stages of `finder run`

```mermaid
flowchart LR
    FD["1. feeds<br/>poll_feeds()"] --> DB[("PostgreSQL 16")]
    DB -->|"ATS links and<br/>company names"| DI["2. discovery<br/>discover_boards()"]
    DIR(["directory of<br/>remote companies"]) --> DI
    DI -->|ats_boards, domains| DB
    DB -->|due sites| CR["3. crawl<br/>crawl_sites()"]
    CR -->|"offers, and boards<br/>found on career pages"| DB
    DB -->|due boards| AT["4. ats<br/>poll_ats()"] --> DB
    DB --> FR["5. freshness<br/>refresh()"] --> DB
    DB --> SH["show / stats / explain"]
```

Each stage is also a command of its own, and one failing doesn't stop the next. Every request of
every stage goes through `crawl/fetcher.py`.

### 2.2 From a page or API record to a stored offer

```mermaid
flowchart LR
    API["feed or ATS record"] --> B["build_offer()<br/>normalize"]
    W["web page"] --> K["classify<br/>posting / listing / other"]
    K -->|listing| Q["frontier"] --> W
    K -->|posting| X["JSON-LD → microdata →<br/>page text → LLM"] --> B
    W -->|embeds an ATS| BO["ats_boards"]
    B --> RO["role filter<br/>roles.yaml"] --> E["eligibility"] --> D["dedupe"] --> S["store"]
```

- The role filter comes before anything that costs money. Seeded boards and sites skip it, and
  `show` applies it again.
- Eligibility decides `eligible / ineligible / unknown` and keeps the evidence.

### 2.3 Module map

| Path | Responsibility |
|---|---|
| `finder/cli.py` | Typer app; commands from CLAUDE.md §8. Heavy imports are lazy. |
| `finder/runs.py` | Loads `config/`, opens database + fetcher, one function per stage, `finder run`. |
| `finder/config.py` | `FinderSettings` (pydantic-settings), env vars prefixed `FINDER_`, `.env` support. |
| `finder/pipeline.py` | `poll_feeds()`, `discover_boards()`, `poll_ats()`, `open_fetcher()`, `crawl_runs` bookkeeping. |
| `finder/roles.py` | Target-role title filter (`config/roles.yaml`). |
| `finder/feeds/` | One module per job feed. |
| `finder/sources/` | One adapter per ATS; `base.py` holds the protocol and `build_offer()`; `registry.py` recognizes ATS URLs and embeds. |
| `finder/sources/boards.py`, `directory.py` | Finding boards and sites, slug guesses, when to poll each board. |
| `finder/crawl/fetcher.py` | Every outbound request: blocklist → robots.txt → rate limit → GET + retries. With `blocks.py` (challenges, login walls), `robots.py`, `ratelimit.py`, `state.py` (what is remembered per host). |
| `finder/crawl/crawler.py` | One site from start to end. With `frontier.py` (URL queue), `discovery.py` (which links matter, sitemaps), `classify.py` (page type), `browser.py` (Playwright). |
| `finder/extract/` | JSON-LD, microdata, page text and LLM extractors, and the cascade over them. |
| `finder/freshness.py` | Closes feed offers whose page is gone and anything unseen for 45 days. |
| `finder/stats.py` | Read-only queries behind `stats` and `explain`. |
| `finder/normalize.py` | Pure functions: titles/seniority, companies/domains, canonical URLs, remote type, employment type, salary, dates. |
| `finder/eligibility/geo.py` | Place names → ISO/region codes; does an area include Colombia? |
| `finder/eligibility/rules.py` | Signals from the location field, title and description (pure). |
| `finder/eligibility/classifier.py` | Precedence, company memory, LLM prompt, `classify_offers()`. |
| `llm/` (top level) | Shared by every component, imports nothing from them: `LLMProvider` protocol, OpenAI-compatible client, Pydantic → strict schema, `LLMSettings` (`FINDER_LLM_*`). Finder reaches it via `FinderSettings.llm` and records calls in `llm_calls` through the `on_call` callback. |
| `finder/dedupe.py` | `offer_id`, `fingerprint`, `merge`, `dedupe_batch`, `collapse_clones` (one job posted once per city). |
| `finder/store.py` | `ensure_company`, `upsert_offers`, `query_offers`, row ↔ model mapping. |
| `finder/seeds.py` | Load/validate/write `config/seeds.yaml`. |
| `schemas/` (top level) | Shared Pydantic schemas: `Offer`, `Eligibility`, `Salary` and their `Literal` types (finder/CLAUDE.md §6). Imports nothing of ours. |
| `db/` (top level) | Shared database layer: `models.py` (every SQLAlchemy table), `engine.py` (`create_engine()`, `session_scope()`), `config.py` (`DatabaseSettings`, `FINDER_DATABASE_URL`, nested as `FinderSettings.database`), `aio.py` (event-loop factory: selector loop on Windows, required by async psycopg). Imports only `schemas`. |
| `finder/log.py` | JSON log formatter: `log.info("skip", extra={"reason": ...})`. |
| `migrations/` | Alembic: `0001` baseline, `0002` index for `show`, `0003` feeds, `0004` boards, crawl schedule, freshness. |

---

## 3. Data model

### 3.1 Entity relationships

Only the most relevant columns are shown; see `db/models.py` for all of them.

```mermaid
erDiagram
    companies ||--o{ offers : "has"
    crawl_runs ||--o{ offers : "last saw"
    crawl_runs ||--o{ frontier_urls : "last fetched"
    crawl_runs ||--o{ llm_calls : "made during"
    domains ||--o{ frontier_urls : "hosts"

    companies {
        bigint id PK
        text name
        text name_normalized
        string domain UK
        string ats "greenhouse | lever | ashby"
        string ats_slug "unique with ats"
        string colombia_eligibility "confirmed_yes | confirmed_no | unknown"
        int offers_found
        int eligible_count
    }

    offers {
        string id PK "sha256(canonical_url)[:16]"
        text canonical_url UK
        text source_url
        bigint company_id FK
        text title
        text title_normalized
        string seniority
        string remote_type "remote | hybrid | onsite | unknown"
        text location_raw
        numeric salary_min
        numeric salary_max
        string salary_currency "ISO 4217"
        string status "open | closed"
        string source_key "board or site that lists it"
        string feed "source to credit"
        int missing_runs "2 means closed"
        string extraction_method "ats | jsonld | feed | microdata | llm"
        string eligibility_verdict "eligible | ineligible | unknown"
        float eligibility_confidence
        text_array eligibility_regions
        text eligibility_evidence
        string dedupe_fingerprint
        bigint last_seen_run_id FK
        timestamptz date_posted
        timestamptz first_seen
        timestamptz last_seen
    }

    crawl_runs {
        bigint id PK
        string kind "poll_feeds | discover | crawl | poll_ats | freshness"
        string status "running | completed | failed | aborted"
        jsonb params
        int pages_fetched
        int offers_found
        int offers_new
        text error
    }

    domains {
        string domain PK
        string status "active | blocked"
        int consecutive_failed_runs
        text robots_txt
        bool js_required
        string source "seed | directory; null if not a site to crawl"
        timestamptz next_crawl_at
        int runs_without_eligible
    }

    ats_boards {
        string ats
        string slug
        string status "candidate | active | missing"
        string source "offer_link | feed_company | directory | crawl"
        int eligible_count
        timestamptz next_poll_at
    }

    frontier_urls {
        bigint id PK
        text url UK
        string domain FK
        int depth
        float priority
        string status "pending | in_progress | done | skipped | failed"
        string page_type "posting | listing | other"
        text etag
        string content_hash
        bigint last_run_id FK
    }

    llm_calls {
        bigint id PK
        bigint crawl_run_id FK
        string purpose "extract | classify | eligibility"
        string model
        int prompt_tokens
        int cache_hit_tokens
        numeric cost_estimate_usd
        bool success
    }
```

Notes:

- Enumerations are `TEXT + CHECK` constraints, not Postgres `ENUM`s (adding a value is a simple
  migration). Their allowed values come from the `Literal` types in `schemas/offer.py`.
- `Offer.salary` and `Offer.eligibility` are flattened into `salary_*` / `eligibility_*` columns.

### 3.2 Offer identity and dedupe

| Concept | Definition |
|---|---|
| `canonical_url` | URL with tracking params (`utm_*`, `gh_src`, `lever-source`, …) and fragment removed, host lowercased, query sorted. Identifying params like `gh_jid` are kept. |
| `id` | First 16 hex chars of `sha256(canonical_url)`. Stable across runs. |
| `fingerprint` | `sha256(company_domain or normalized company, title_normalized, remote_type, regions)`. When eligibility yields no regions, the normalized `location_raw` stands in. |
| Match order | 1) same `canonical_url`, 2) same `fingerprint` (prefers an `open` row). |
| Merge | Primary record = better extraction method (`ats > jsonld > feed > microdata > llm`, newer wins ties). Different sources fill each other's empty fields; a **re-poll** (same URL + same method) fully replaces the old record. Across sources, a known eligibility verdict beats `unknown`; a re-poll takes the new verdict. |

---

## 4. How it works

### 4.1 `finder poll-ats`

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant CLI as cli.py
    participant P as pipeline.poll_ats
    participant A as ATS adapter
    participant F as Fetcher
    participant API as ATS board API
    participant N as normalize / build_offer
    participant D as dedupe
    participant S as store
    participant DB as Postgres

    U->>CLI: finder poll-ats [--ats X --slug Y]
    CLI->>CLI: load seeds.yaml, open_fetcher()
    CLI->>P: poll_ats(engine, fetcher, boards)
    P->>DB: INSERT crawl_runs (status=running)
    par for each board (semaphore = max_concurrency)
        P->>A: fetch_offers(slug, context)
        A->>F: get(board JSON URL)
        F->>API: GET (blocklist, robots, rate limit, retries)
        API-->>F: JSON
        F-->>A: response
        loop each job record
            A->>N: RawPosting → build_offer()
            N-->>A: Offer (not classified yet)
        end
        Note over A: malformed records are logged and skipped
        A-->>P: list of Offers
        P->>P: classify_offers() (company memory, rules, LLM if undecided)
        P->>D: dedupe_batch(offers)
        D-->>P: unique offers
        P->>P: acquire write_lock (serialize DB writes)
        P->>S: ensure_company() + upsert_offers()
        S->>DB: SELECT by canonical_url, then by fingerprint
        S->>DB: INSERT new / UPDATE merged (own transaction)
    end
    P->>DB: UPDATE crawl_runs (completed / failed, counters, errors)
    P-->>CLI: PollReport
    CLI-->>U: table: board, found, new, updated, eligible, unknown, error
```

- One bad board never affects another: each board is fetched and stored independently, and its
  failure is recorded in the report (and `crawl_runs.error`).
- The CLI exits with code 1 if any board failed.

- Discovered boards that are due are polled too, only for target roles. A guessed board that answers
  404 becomes `missing`; one without eligible offers is polled less and less often (`poll_delay`).
- An offer missing from its board twice in a row is closed.

### 4.1b Crawling one site

```mermaid
flowchart TD
    P["career page, usual paths,<br/>homepage, sitemap"] --> F["frontier (Postgres)"]
    F -->|best URL that is due| G["fetch (conditional GET)"]
    G -->|challenge or login wall| BL["host blocked, stop"]
    G -->|ATS embedded or redirected to| BO["hand over to poll-ats, stop"]
    G -->|no data, hardly any text| PW["render with Playwright,<br/>remember js_required"] --> C
    G --> C{"page type"}
    C -->|listing| L["queue links that may be<br/>target roles"] --> F
    C -->|posting| X["extract"]
    C -->|other| N["follow career links"] --> F
```

- The frontier survives between runs: a crawl that hits its page cap continues next time. Listings
  are read daily, postings every 3 days.
- An offer is closed when its page returns 404/410, its `validThrough` passes, or it is missing from
  two complete crawls. A crawl with errors closes nothing.
- Sites without eligible offers are visited after 3, 6, 12… up to 30 days.
- `crawl` notes the ATS of sites it can't read (`unsupported-ats: workable`), which shows what adapter
  to write next.

### 4.2 One polite request (`Fetcher.get`)

```mermaid
sequenceDiagram
    autonumber
    participant C as caller
    participant F as Fetcher
    participant B as Blocklist
    participant R as RobotsCache
    participant L as RateLimiter
    participant H as remote host

    C->>F: get(url)
    loop each redirect hop (max 5)
        F->>B: is_blocked(host)?
        alt blocked
            F-->>C: SkippedError("blocklist")
        end
        F->>R: policy_for(url)
        Note over R: per-origin lock: concurrent callers<br/>share one robots.txt fetch (24 h TTL)
        alt disallowed
            F-->>C: SkippedError("robots_disallow")
        end
        loop attempt (max 1 + 3 retries)
            F->>L: acquire(host, crawl_delay)
            Note over L: default 1 req/s per host,<br/>domains.yaml overrides, Crawl-delay
            F->>H: GET
            alt 429 / 503 / network error
                F->>F: sleep(Retry-After or exp. backoff + jitter)
            else other status
                H-->>F: response
            end
        end
        alt 3xx with Location
            F->>F: follow next hop
        else
            F-->>C: response
        end
    end
```

robots.txt follows RFC 9309: 4xx (or more than 5 redirects) means *allow all*; 5xx or an
unreachable host means *disallow all* for 10 minutes; a robots.txt that redirects into the
blocklist means *disallow all*. It is kept in `domains`, so later runs don't ask again within 24 h.

A CAPTCHA, a JS/Cloudflare challenge or a login wall blocks the host at once; so do three runs in a
row in which it only failed. Nothing is requested from a blocked host again. If that was a mistake:
`UPDATE domains SET status = 'active', consecutive_failed_runs = 0 WHERE domain = '…'`.

### 4.3 Eligibility decision

```mermaid
flowchart TD
    L{"Location field<br/>says who can apply?"} -->|yes, nothing contradicts it| V1["verdict<br/>(method ats / structured)"]
    L -->|no, or contradicted| M{"Company memory"}
    M -->|confirmed_no| NO["ineligible"]
    M -->|yes / unknown| R{"Rules on title<br/>and description"}
    R -->|one-sided| V2["verdict (method rules)"]
    R -->|nothing, but company<br/>confirmed_yes and remote| Y["eligible, confidence 0.6"]
    R -->|nothing or contradictory| C{"Same posting already<br/>judged by the LLM?"}
    C -->|yes| V3["stored verdict"]
    C -->|no| Q["LLM; its quote must be<br/>in the posting"]
    Q -->|off, over budget,<br/>failed or unsure| U["unknown"]
    Q -->|ok| V4["verdict (method llm)"]
```

- A US-only location is reopened only by an explicit Colombia/LATAM mention in the text.
- On-site/hybrid roles: outside Colombia → `ineligible`; in Colombia → `unknown`.
- To fix a wrong verdict, add the sentence to the tables in `tests/test_eligibility_rules.py`, then
  adjust `rules.py` or `geo.py`. If you change the LLM prompt, bump `PROMPT_VERSION`.
- To override what was learned about a company, edit `companies.colombia_eligibility` in SQL; new
  explicit evidence in a later poll replaces it.

### 4.4 Key rules in plain words

- **Crawling rules are fixed**: always respect robots.txt and the blocklist; no anti-bot evasion,
  no proxies, no login walls. They apply to the ATS APIs too.
- **Normalization is pure** (`normalize.py`), so it's table-tested without I/O:
  - Titles: seniority is split off (`"Sr. Backend Engineer (Remote - LATAM)"` →
    `backend engineer`, `senior`). A segment is stripped only if it's *entirely* a location;
    "Global Payments" stays. "Semi Senior"/"SSR" → `mid`.
  - Salary: structured ATS fields first, then a conservative text parse that needs a currency
    marker and a range, and rejects implausible amounts and stipends/budgets. A bare `$` is not
    assumed to be USD.
  - Remote type: ATS field first, then keywords; no keyword → `unknown`, never `onsite`.
- **Judgment calls** are marked in the code with `# DECISION:` comments; grep for them.

---

## 5. Quick start

Prerequisites: [uv](https://docs.astral.sh/uv/) (recent; it provides Python 3.15), Docker.
Commands are for bash (Git Bash works on Windows).

```bash
# 1. Python env (stable 3.15.x; a 3.15 beta crashes greenlet/mypy)
uv sync

# 2. Postgres 16 on host port 5433 (5432 may be taken by a native install)
docker compose up -d

# 3. Settings
cp .env.example .env          # defaults already match docker-compose

# 4. Schema
uv run alembic upgrade head

# 5. Browser for JavaScript pages (optional; FINDER_BROWSER=false turns it off)
uv run playwright install chromium

# 6. Run and look
uv run finder run
uv run finder show
```

A run takes about 10 minutes, mostly spent waiting between requests. Run it once a day: it takes only
what is due, and works through the discovered boards and sites over the first days.

Connect a DB client (pgAdmin, DBeaver, psql) with host `localhost`, port **5433**,
database/user/password `finder`. The `finder_test` database is wiped by the test suite.

### CLI reference

| Command | What it does |
|---|---|
| `finder run` | Everything that is due: feeds, discovery, crawl, ATS boards, freshness. |
| `finder poll-feeds [--feed himalayas]` | Poll the job feeds in `feeds.yaml`. |
| `finder discover-boards [--ats lever]` | Find ATS boards and company sites. `poll-ats` and `crawl` then check them. |
| `finder poll-ats` | Poll seeded boards plus discovered ones that are due. |
| `finder poll-ats --ats lever --slug acme` | Poll one board (seeded or not). |
| `finder crawl` | Crawl the sites that are due. |
| `finder crawl --domain acme.com --max-pages 50` | Crawl one site now, due or not, keeping every role. |
| `finder seed add <target>` | Add `ats:slug`, an ATS board URL, or a domain. Refuses blocklisted domains. |
| `finder show` | Open, **eligible** offers with a target-role title. |
| `finder show --all --any-role --since 7d --format json --limit 20` | Also unknown and ineligible ones, and other titles; posted (or first seen) in the last 7 days, as JSON. |
| `finder stats` | Yield per source, boards, sites, LLM cost, blocked domains, recent runs. |
| `finder explain <id>` | Why an offer got its verdict, and how it was extracted. |

### Configuration

| Where | What |
|---|---|
| `.env` / `FINDER_*` env vars | `DATABASE_URL`, `LLM_*` (the LLM step is off until `LLM_API_KEY` and `LLM_MODEL` are set), `CONTACT_EMAIL` (added to the User-Agent), `USER_AGENT`, `LOG_LEVEL`, crawl defaults (`RATE_LIMIT_PER_SECOND`, `MAX_CONCURRENCY`, `MAX_BOARDS_PER_RUN`, `MAX_SITES_PER_RUN`, `BROWSER`, …). See `.env.example` and `finder/config.py`. |
| `config/roles.yaml` | Titles to keep (include / exclude). The first file to tune. |
| `config/feeds.yaml` | Which feeds to poll, and their searches. |
| `config/seeds.yaml` | Optional favorites, polled every run and kept whatever the title: ATS boards (bare slug or `{slug, company, domain}`) and company domains. Lever/Ashby feeds have no company name, so set `company` for nicer records. |
| `config/domains.yaml` | Per-domain overrides: rate, depth, page cap, `js_required`. |
| `config/blocklist.txt` | One domain per line; subdomains are blocked too. |

Logs are JSON lines on stderr; every skip, retry and failure carries a `reason`.

---

## 6. Developer workflow

```bash
uv run pytest                 # all tests (DB tests skip if nothing listens on :5433)
uv run pytest -m "not db"     # without Postgres
uv run ruff check . && uv run ruff format --check .
uv run mypy                   # strict on finder/
```

- **Tests never touch the network or a real LLM**: HTTP is mocked with `respx`, clocks are fake
  (`tests/fakes.py`), fixtures in `tests/fixtures/` are trimmed real-shaped payloads.
- **DB tests** migrate a fresh `finder_test` schema and check that the migrations match the
  models (no drift). If you change `db/models.py`, add an Alembic revision:
  `uv run alembic revision --autogenerate -m "..."`, then review it.
- **Adding an ATS**: write `finder/sources/<ats>.py` with a pure `parse_*()` → `RawPosting` and a
  `BaseAtsAdapter` subclass, register it in `registry.py` (adapter + URL patterns), add it to
  `AtsName` in `seeds.py`, and add a fixture plus tests in `tests/test_sources.py`.
- **Each milestone** ends with green tests, ruff and mypy clean, and a `CHANGELOG.md` entry.

### Gotchas

- **Windows + async psycopg** needs a selector event loop: always go through `finder.aio.run()`
  / `aio.loop_factory` (CLI, Alembic and tests already do).
- **Pylance vs mypy**: for errors only Pylance reports, use
  `# pyright: ignore[<rule>]`; a bare `# type: ignore` fails strict mypy as "unused".
- **The schema is out of date** after an update: run `uv run alembic upgrade head`.
- **Playwright runs on its own thread** (`crawl/browser.py`): it needs subprocesses, which the selector
  loop doesn't support on Windows.
