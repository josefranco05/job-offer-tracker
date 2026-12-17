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

| Milestone | Scope | State |
|---|---|---|
| 1. Skeleton | uv project, Postgres in Docker, config, DB schema, Alembic, CLI stub | ✅ done |
| 2. ATS adapters | Greenhouse / Lever / Ashby, seeds, `poll-ats`, normalize, dedupe, store | ✅ done |
| 3. Eligibility | structured → company memory → rules → LLM | ✅ done |
| 4. Crawler core | frontier, discovery, HTML ATS fingerprinting | ⏳ next |
| 5. Extraction cascade | JSON-LD, microdata, LLM fallback, page classification | planned |
| 6. Freshness & stats | closing offers, yield stats, `stats`, `explain` | planned |
| 7. Playwright | JS-rendered pages | planned |

What works end to end right now: **`poll-ats` → normalized, classified offers in Postgres →
`show`** (eligible only; `--all` adds unknown and ineligible ones).

---

## 2. Architecture

### 2.1 Components (current code)

```mermaid
flowchart LR
    subgraph CLI["finder/cli.py (Typer)"]
        POLL["poll-ats"]
        SHOW["show"]
        SEED["seed add"]
        STUB["crawl / stats / explain<br/>(not implemented)"]
    end

    subgraph CFG["config/"]
        SEEDS[("seeds.yaml")]
        DOMS[("domains.yaml")]
        BL[("blocklist.txt")]
        ENV[(".env / FINDER_*")]
    end

    subgraph PIPE["finder/pipeline.py"]
        PA["poll_ats()<br/>concurrent boards,<br/>one transaction per board"]
    end

    subgraph SRC["finder/sources/"]
        REG["registry.py<br/>adapter lookup +<br/>URL fingerprinting"]
        GH["greenhouse.py"]
        LV["lever.py"]
        AB["ashby.py"]
        BASE["base.py<br/>RawPosting → Offer"]
    end

    subgraph CRAWL["finder/crawl/ (polite HTTP)"]
        FET["fetcher.py"]
        BLK["blocklist.py"]
        ROB["robots.py<br/>per-origin cache + lock"]
        RL["ratelimit.py<br/>per-host spacing"]
    end

    NORM["normalize.py<br/>titles, salary, URLs,<br/>remote type, dates"]
    ELIG["eligibility/<br/>geo, rules, classifier"]
    LLM["llm/<br/>provider, strict schema,<br/>budget"]
    DED["dedupe.py<br/>id, fingerprint, merge"]
    STORE["store.py<br/>upserts + show query"]
    DB[("PostgreSQL 16<br/>finder/models/database.py")]
    ATS(["Greenhouse / Lever / Ashby<br/>public board APIs"])

    POLL --> SEEDS
    SEED --> SEEDS
    SEED --> REG
    POLL --> PA
    PA --> REG --> GH & LV & AB
    GH & LV & AB --> BASE --> NORM
    GH & LV & AB --> FET
    FET --> BLK & ROB & RL
    FET -->|httpx| ATS
    BLK --> BL
    RL --> DOMS
    PA --> ELIG --> DED --> STORE --> DB
    ELIG -.->|only if undecided| LLM
    SHOW --> STORE
    CLI --> ENV
```

### 2.2 Target pipeline (CLAUDE.md §7)

Solid boxes exist; dashed ones arrive in later milestones.

```mermaid
flowchart LR
    S[seeds] --> D[discovery]:::todo --> F[frontier]:::todo --> FE[fetch]
    FE --> C[classify]:::todo --> X[extract]
    X --> N[normalize] --> E[eligibility] --> DD[dedupe] --> ST[store]
    S -->|ATS boards| X
    classDef todo stroke-dasharray: 5 5,color:#888
```

- **Today**: ATS seeds skip straight to *extract* (the adapter is the extractor), then
  normalize → eligibility → dedupe → store.
- **Extraction cascade** (M5): ATS adapter → JSON-LD `JobPosting` → microdata/OpenGraph →
  LLM, stopping at the first one that yields title + company + description.
- **Eligibility** runs *before* anything costly downstream and decides
  `eligible / ineligible / unknown` with evidence.

### 2.3 Module map

| Path | Responsibility |
|---|---|
| `finder/cli.py` | Typer app; commands from CLAUDE.md §8. Heavy imports are lazy. |
| `finder/config.py` | `Settings` (pydantic-settings), env vars prefixed `FINDER_`, `.env` support. |
| `finder/pipeline.py` | Orchestration: `open_fetcher()`, `poll_ats()`, `crawl_runs` bookkeeping. |
| `finder/sources/` | One adapter per ATS; `base.py` holds the protocol and `build_offer()`. |
| `finder/crawl/` | Every outbound request: blocklist → robots.txt → rate limit → GET + retries. |
| `finder/normalize.py` | Pure functions: titles/seniority, companies/domains, canonical URLs, remote type, employment type, salary, dates. |
| `finder/eligibility/geo.py` | Place names → ISO/region codes; does an area include Colombia? |
| `finder/eligibility/rules.py` | Signals from the location field, title and description (pure). |
| `finder/eligibility/classifier.py` | Precedence, company memory, LLM prompt, `classify_offers()`. |
| `finder/llm/` | `LLMProvider` protocol, OpenAI-compatible client, Pydantic → strict schema. |
| `finder/dedupe.py` | `offer_id`, `fingerprint`, `merge`, `dedupe_batch`. |
| `finder/store.py` | `ensure_company`, `upsert_offers`, `query_offers`, row ↔ model mapping. |
| `finder/seeds.py` | Load/validate/write `config/seeds.yaml`. |
| `finder/models/offer.py` | Pydantic `Offer`, `Eligibility`, `Salary` (CLAUDE.md §6). |
| `finder/models/database.py` | SQLAlchemy tables, engine and `session_scope()`. |
| `finder/log.py` | JSON log formatter: `log.info("skip", extra={"reason": ...})`. |
| `finder/aio.py` | Event-loop factory (selector loop on Windows, required by async psycopg). |
| `migrations/` | Alembic: `0001` baseline, `0002` index for `show`. |

---

## 3. Data model

### 3.1 Entity relationships

Only the most relevant columns are shown; see `finder/models/database.py` for all of them.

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
        int missing_runs "2 means closed (M6)"
        string extraction_method "ats | jsonld | microdata | llm"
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
        string kind "poll_ats | crawl"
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
        int runs_without_eligible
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

Tables that are **written today**: `offers`, `companies`, `crawl_runs`, `llm_calls`. The schema
for `domains` and `frontier_urls` exists already and gets used from milestones 4–6.

Notes:

- Enumerations are `TEXT + CHECK` constraints, not Postgres `ENUM`s (adding a value is a simple
  migration). Their allowed values come from the `Literal` types in `finder/models/offer.py`.
- `Offer.salary` and `Offer.eligibility` are flattened into `salary_*` / `eligibility_*` columns.

### 3.2 Offer identity and dedupe

| Concept | Definition |
|---|---|
| `canonical_url` | URL with tracking params (`utm_*`, `gh_src`, `lever-source`, …) and fragment removed, host lowercased, query sorted. Identifying params like `gh_jid` are kept. |
| `id` | First 16 hex chars of `sha256(canonical_url)`. Stable across runs. |
| `fingerprint` | `sha256(company_domain or normalized company, title_normalized, remote_type, regions)`. When eligibility yields no regions, the normalized `location_raw` stands in. |
| Match order | 1) same `canonical_url`, 2) same `fingerprint` (prefers an `open` row). |
| Merge | Primary record = better extraction method (`ats > jsonld > microdata > llm`, newer wins ties). Different sources fill each other's empty fields; a **re-poll** (same URL + same method) fully replaces the old record. Across sources, a known eligibility verdict beats `unknown`; a re-poll takes the new verdict. |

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
blocklist means *disallow all*.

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

# 5. Seed some boards (ats:slug, a board URL, or a company domain)
uv run finder seed add greenhouse:gitlab
uv run finder seed add https://jobs.lever.co/palantir
uv run finder seed add ashby:ramp

# 6. Poll and look
uv run finder poll-ats
uv run finder show --all
```

Connect a DB client (pgAdmin, DBeaver, psql) with host `localhost`, port **5433**,
database/user/password `finder`. The `finder_test` database is wiped by the test suite.

### CLI reference

| Command | What it does |
|---|---|
| `finder poll-ats` | Poll every board in `seeds.yaml`. |
| `finder poll-ats --ats lever --slug acme` | Poll one board (seeded or not). |
| `finder seed add <target>` | Add `ats:slug`, an ATS board URL, or a domain. Refuses blocklisted domains. |
| `finder show` | Open, **eligible** offers. |
| `finder show --all --since 7d --format json --limit 20` | All open offers, posted (or first seen) in the last 7 days, as JSON. |
| `finder crawl` / `stats` / `explain` | Stubs; exit code 3 ("not implemented yet"). |

### Configuration

| Where | What |
|---|---|
| `.env` / `FINDER_*` env vars | `DATABASE_URL`, `LLM_*` (the LLM step is off until `LLM_API_KEY` and `LLM_MODEL` are set), `CONTACT_EMAIL` (added to the User-Agent), `USER_AGENT`, `LOG_LEVEL`, crawl defaults (`RATE_LIMIT_PER_SECOND`, `MAX_CONCURRENCY`, …). See `.env.example` and `finder/config.py`. |
| `config/seeds.yaml` | ATS boards (bare slug or `{slug, company, domain}`) and company domains. Lever/Ashby feeds have no company name, so set `company` for nicer records. |
| `config/domains.yaml` | Per-host overrides; `rate_limit_per_second` is applied today, the rest from M4. |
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
  models (no drift). If you change `database.py`, add an Alembic revision:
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
- **Offers polled before milestone 3** stay `unknown` until the next `poll-ats`.
