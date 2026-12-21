# Architecture & quick up to speed

The **finder** is the first component of a personal "reverse ATS": it discovers remote job
offers, normalizes them into one schema, decides whether a Colombia-based remote candidate can
apply, deduplicates them and stores them in Postgres.

The **tailor** is the second component: for one offer the owner picks, it builds a truthful,
ATS-friendly CV from the owner's master profile (§4.5). The two share the top-level packages `db/`, `schemas/`,
`llm/`, `web/`, `candidate/`, `offers/` and `common/`, and never import each other.

Guiding principle for the finder: **signal over volume**. An offer the owner can't apply to is noise; when in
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

**Tailor:** all seven milestones of `tailor/CLAUDE.md` are done, URL input included: the fetcher
and extraction moved from `finder` to the shared `web/` package so both components use them.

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
every stage goes through `web/fetch/fetcher.py`.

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
| `cli/finder.py` (top level) | The `finder` command: Typer app, commands from finder/CLAUDE.md §8. Heavy imports are lazy. `cli/` is the top layer: it imports components, nothing imports it. |
| `finder/runs.py` | Loads `config/`, opens database + fetcher, one function per stage, `finder run`. |
| `finder/config.py` | `FinderSettings` (pydantic-settings), env vars prefixed `FINDER_`, `.env` support. |
| `finder/pipeline.py` | `poll_feeds()`, `discover_boards()`, `poll_ats()`, `crawl_runs` bookkeeping. |
| `offers/` (top level) | Reading offers, for every component. `queries.py`: `query_offers()`. `roles.py`: target-role title filter (`config/roles.yaml`). `posting.py`, `posting_url.py`: a posting from the DB, a file or a URL (read through `web/`). `analysis.py`: what a posting asks for, with verbatim filtering and a cache in `offer_analyses`. Imports `common`, `db`, `schemas`, `llm` and `web`. |
| `finder/feeds/` | One module per job feed. |
| `finder/sources/` | One adapter per ATS; `base.py` holds the protocol and `build_offer()`; `registry.py` recognizes ATS URLs and embeds. |
| `finder/sources/boards.py`, `directory.py` | Finding boards and sites, slug guesses, when to poll each board. |
| `finder/crawl/crawler.py` | One site from start to end. With `frontier.py` (URL queue), `discovery.py` (which links matter, sitemaps), `classify.py` (page type). |
| `finder/extract/` | `cascade.py` runs the shared extractors in order and builds offers; `location.py` finds a posting's location when its markup has none. |
| `finder/freshness.py` | Closes feed offers whose page is gone and anything unseen for 45 days. |
| `finder/stats.py` | Read-only queries behind `stats` and `explain`. |
| `finder/eligibility/geo.py` | Place names → ISO/region codes; does an area include Colombia? |
| `finder/eligibility/rules.py` | Signals from the location field, title and description (pure). |
| `finder/eligibility/classifier.py` | Precedence, company memory, LLM prompt, `classify_offers()`. |
| `llm/` (top level) | Shared by every component, imports nothing from them: `LLMProvider` protocol, OpenAI-compatible client, Pydantic → strict schema, `LLMSettings` (`FINDER_LLM_*`). Finder reaches it via `FinderSettings.llm` and records calls in `llm_calls` through the `on_call` callback. |
| `finder/dedupe.py` | `offer_id`, `fingerprint`, `merge`, `dedupe_batch`, `collapse_clones` (one job posted once per city). |
| `finder/store.py` | `ensure_company`, `upsert_offers`, closing offers, model → row mapping. |
| `finder/seeds.py` | Load/validate/write `config/seeds.yaml`. |
| `schemas/` (top level) | Shared schemas: `Offer`, `Eligibility`, `Salary` and their `Literal` types (finder/CLAUDE.md §6), `RawPosting` (`posting.py`, a posting before normalization), and `normalize.py` (pure functions: titles/seniority, companies/domains, canonical URLs, remote type, employment type, salary, dates). Imports nothing of ours. |
| `web/` (top level) | Shared web layer, imports only `db`, `schemas` and `llm`. `fetch/fetcher.py`: every outbound request, blocklist → robots.txt → rate limit → GET + retries, with `blocks.py` (challenges, login walls), `robots.py`, `ratelimit.py`, `state.py` (what is remembered per host, in `domains`), `browser.py` (Playwright), `domains.py` (`config/domains.yaml`) and `factory.py` (`open_fetcher()`). `page.py`: a fetched page. `extract/`: JSON-LD, microdata and LLM extractors. `config.py`: `FetchSettings` (`FINDER_CONTACT_EMAIL`, `FINDER_RATE_LIMIT_PER_SECOND`, ...), nested as `FinderSettings.fetch` and `TailorSettings.fetch`. |
| `db/` (top level) | Shared database layer: `models.py` (every SQLAlchemy table), `engine.py` (`create_engine()`, `session_scope()`), `config.py` (`DatabaseSettings`, `FINDER_DATABASE_URL`, nested as `FinderSettings.database`). `llm_calls.py`: `record_llm_call()`. Driver: asyncpg. Imports only `schemas` and `llm`. |
| `common/` (top level) | Helpers with no domain of their own, imports nothing of ours. `text.py`: `fold`, number and unit parsing, term matching. `log.py`: JSON logging (`log.info("skip", extra={"reason": ...})`) for the finder, plain lines for the tailor. |
| `schemas/profile.py`, `schemas/analysis.py` | The master profile schema and `OfferAnalysis`, shared because the scorer will read them too. |
| `db/convert.py` | `row_to_offer()`: an `offers` row → `schemas.Offer`. Used by finder and tailor. |
| `cli/errors.py` (top level) | `fail()` and `run_db()`: how every command reports a failure. |
| `cli/tailor.py` (top level), `tailor/make.py` | The `tailor` command; `make_cv()` runs the pipeline for one offer, `render_draft()` the render + ATS check. |
| `candidate/` (top level) | The candidate's side, imports only `common` and `schemas`. `profile.py`: load and check the master profile, build the `ProfileIndex` (aliases, recency). `match.py`: which profile skills an offer's requirements ask for. |
| `tailor/select.py`, `tailor/write.py` | Deterministic fact selection; `tailor_write` with one retry, then drop what's still invalid. Cover note. |
| `tailor/validate.py`, `tailor/review.py` | The deterministic validator (errors and warnings) and the `tailor_check` review (warnings only). |
| `tailor/coverage.py`, `tailor/draft.py` | Coverage report; `Draft` model and its YAML round-trip. |
| `tailor/render/` | `typst.py` (JSON → Typst → PDF, page fitting) and `ats_check.py` (pypdf read-back). Template in `tailor/templates/cv.typ`. |
| `tailor/store.py` | `tailored_cvs`. |
| `migrations/` | Alembic: `0001` baseline, `0002` index for `show`, `0003` feeds, `0004` boards, crawl schedule, freshness, `0005` offer analyses and tailor purposes, `0006` tailored CVs, `0007` purpose `tailor_analyze` → `analyze`. |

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
    offers |o--o{ offer_analyses : "analyzed as"
    offers |o--o{ tailored_cvs : "tailored for"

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
        string purpose "extract | classify | eligibility | analyze | tailor_*"
        string model
        int prompt_tokens
        int cache_hit_tokens
        numeric cost_estimate_usd
        bool success
    }

    offer_analyses {
        string key PK "sha256(title, description, prompt version)"
        string offer_id FK "null for --file postings"
        string prompt_version
        string model
        jsonb analysis
    }

    tailored_cvs {
        bigint id PK
        string offer_id FK
        text company
        text title
        string language "en | es"
        text out_dir UK
        string profile_hash
        jsonb analysis
        jsonb draft
        jsonb coverage
        text pdf_path
        string rendered_draft_hash
        string status "draft | approved"
        numeric cost_usd
        timestamptz approved_at
    }
```

Notes:

- Enumerations are `TEXT + CHECK` constraints, not Postgres `ENUM`s (adding a value is a simple
  migration). Their allowed values come from the `Literal` types in `schemas/offer.py`.
- `Offer.salary` and `Offer.eligibility` are flattened into `salary_*` / `eligibility_*` columns.
- The tailor's foreign keys to `offers` are `ON DELETE SET NULL`: a CV outlives its offer.
  `llm_calls.crawl_run_id` is null for tailor calls.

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
    participant CLI as cli/finder.py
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
- **Normalization is pure** (`schemas/normalize.py`), so it's table-tested without I/O:
  - Titles: seniority is split off (`"Sr. Backend Engineer (Remote - LATAM)"` →
    `backend engineer`, `senior`). A segment is stripped only if it's *entirely* a location;
    "Global Payments" stays. "Semi Senior"/"SSR" → `mid`.
  - Salary: structured ATS fields first, then a conservative text parse that needs a currency
    marker and a range, and rejects implausible amounts and stipends/budgets. A bare `$` is not
    assumed to be USD.
  - Remote type: ATS field first, then keywords; no keyword → `unknown`, never `onsite`.
- **Judgment calls** are marked in the code with `# DECISION:` comments; grep for them.

### 4.5 Tailor: one offer → one CV

```mermaid
flowchart LR
    O["offer<br/>DB id, --file or --url"] --> A["analyze<br/>LLM, cached"]
    A --> S["select<br/>deterministic"]
    P[("master profile<br/>profile/master.yaml")] --> S
    S --> W["write<br/>tailor_write, 1 retry"]
    W --> V["validate<br/>deterministic"]
    V --> C["coverage.md"]
    V --> D["draft.yaml"]
    D -->|"owner edits"| V2["check"]
    V2 --> R["render<br/>Typst, page fitting"] --> K["ATS check<br/>pypdf"] --> PDF["cv.pdf"]
    PDF -->|"owner decides"| AP["approve"]
```

- **Tailored, never invented.** Every CV line carries the IDs of the facts it comes from. The
  deterministic validator decides: numbers must be in the cited facts' metrics, technologies in
  the profile (and, in a bullet, in the cited facts), verbs no stronger than the facts' scope,
  companies and titles from the profile. The `tailor_check` LLM review can only add warnings.
- **Input.** A URL the finder already stored is read from `offers`, with its ID. Any other URL is
  fetched once through `web/fetch` (robots.txt, blocklist, rate limit, blocked hosts) and read by
  `web/extract`: JSON-LD or microdata, then the page's title and text, then the LLM (`extract`).
- **Analysis** keeps only requirements quoted in the posting and is cached in `offer_analyses`.
  The offer's wording reaches the CV only through aliases in the profile.
- **Selection** is pure: requirement skills → profile skills via the alias index, then facts scored
  by musts, nice-to-haves, recency and scope. The 3 most recent roles are always kept.
- **Writing** gets the analysis, the selected facts and the summaries, never contact details. It may
  cite only the IDs it was given. One retry with the errors and any copied or padded lines, then invalid lines are dropped and
  reported. Nothing is invented to fix a line.
- **Rendering** passes the draft to Typst as JSON (`sys.inputs`), so text can't inject markup. If
  the CV is too long, projects go first, then older roles' bullets. The ATS check reads the PDF back
  and fails on missing name, email, headings, companies or dates, garbled glyphs, or too many pages.
- **The owner decides.** `approve` requires the PDF to match the current draft. Nothing is sent
  anywhere.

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
| `tailor profile validate` / `profile stats` | Check the master profile; counts of roles, facts, skills. |
| `tailor make <id>` / `--file posting.txt --company X` / `--url URL` | Draft CV, coverage report and (if valid) PDF in `out/<date>_<company>_<title>/`. Options: `--lang`, `--pages`, `--cover-note`, `--no-review`, `--no-render`. |
| `tailor check <draft.yaml> [--llm]` | Validate a hand-edited draft. |
| `tailor render <draft.yaml>` | Validate, render, ATS check. |
| `tailor approve <draft.yaml>` / `list [--status]` / `open <id>` | Workflow: mark approved, list CVs, open the latest PDF for an offer. |

### Configuration

| Where | What |
|---|---|
| `.env` / `FINDER_*` env vars | `DATABASE_URL`, `LLM_*` (the LLM step is off until `LLM_API_KEY` and `LLM_MODEL` are set), `CONTACT_EMAIL` (added to the User-Agent), `USER_AGENT`, `LOG_LEVEL`, crawl defaults (`RATE_LIMIT_PER_SECOND`, `MAX_CONCURRENCY`, `MAX_BOARDS_PER_RUN`, `MAX_SITES_PER_RUN`, `BROWSER`, …). See `.env.example` and `finder/config.py`. |
| `config/roles.yaml` | Titles to keep (include / exclude). The first file to tune. |
| `config/feeds.yaml` | Which feeds to poll, and their searches. |
| `config/seeds.yaml` | Optional favorites, polled every run and kept whatever the title: ATS boards (bare slug or `{slug, company, domain}`) and company domains. Lever/Ashby feeds have no company name, so set `company` for nicer records. |
| `config/domains.yaml` | Per-domain overrides: rate, depth, page cap, `js_required`. |
| `config/blocklist.txt` | One domain per line; subdomains are blocked too. |
| `TAILOR_*` env vars | `PROFILE_PATH`, `OUTPUT_DIR`, `WRITE_MODEL` (stronger model for writing only), `MAX_LLM_CALLS`, `LOG_LEVEL`. The tailor reuses `FINDER_DATABASE_URL` and `FINDER_LLM_*`. See `tailor/config.py`. |
| `profile/master.yaml` | The owner's master profile (gitignored). Start from `examples/master.example.yaml`. |

Logs are JSON lines on stderr; every skip, retry and failure carries a `reason`.

---

## 6. Developer workflow

```bash
uv run pytest                 # all tests (DB tests skip if nothing listens on :5433)
uv run pytest -m "not db"     # without Postgres
uv run ruff check . && uv run ruff format --check .
uv run mypy                   # strict on every package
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

- **A failure to connect is an `OperationalError`**: asyncpg reports network errors as plain
  `OSError`, so `db.engine.create_engine` turns every failure to connect (server down, wrong
  password or database) into `OperationalError`. Catch that, not `OSError`.
- **Pylance vs mypy**: for errors only Pylance reports, use
  `# pyright: ignore[<rule>]`; a bare `# type: ignore` fails strict mypy as "unused".
- **The schema is out of date** after an update: run `uv run alembic upgrade head`.
- **Playwright runs on its own thread** (`web/fetch/browser.py`), on its sync API. It started there
  because psycopg needed a selector loop on Windows; with asyncpg the async API would work too.
