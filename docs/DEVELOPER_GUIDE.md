# Developer Guide

How to set up, change, test and contribute to the **finder** and the **tailor**. Each component's
rules are in its own `CLAUDE.md` (`finder/CLAUDE.md`, `tailor/CLAUDE.md`); the root `CLAUDE.md`
holds what applies to all of them.

Read these three documents, in this order:

1. [CLAUDE.md](CLAUDE.md): **the spec.** Scope, crawling rules, stack, data model, pipeline. When
   this guide and CLAUDE.md disagree, CLAUDE.md wins.
2. [ARCHITECTURE.md](ARCHITECTURE.md): how the code fits together today: diagrams, module map,
   data model, eligibility flow.
3. This guide: how to work on it day to day.

[USER_GUIDE.md](USER_GUIDE.md) explains the tool from the user's side. Read it if you've never run
the tool.

---

## Contents

1. [Principles](#1-principles)
2. [Setup](#2-setup)
3. [A tour of the code](#3-a-tour-of-the-code)
4. [Everyday workflow](#4-everyday-workflow)
5. [Testing](#5-testing)
6. [Conventions](#6-conventions)
7. [Recipes](#7-recipes)
8. [Gotchas](#8-gotchas)
9. [Before you submit](#9-before-you-submit)

---

## 1. Principles

Four ideas explain most design choices in this codebase. Keep them in mind when you change
anything.

- **Signal over volume.** An offer the owner can't apply to is noise. When a requirement is
  ambiguous, pick the option that yields fewer, more eligible offers, and leave a `# DECISION:`
  comment saying why.
- **The crawling rules are fixed** (CLAUDE.md §3). Respect robots.txt, no anti-bot evasion, public
  pages only, no personal data beyond the posting. These rules get no flags, settings or "just for
  testing" bypasses. Any change that weakens them will be rejected.
- **Cheap before expensive.** The role filter runs before eligibility; structured data and rules run
  before the LLM. The LLM is a fallback, never the first tool.
- **Pure core, async edges.** Parsing, normalization and rules are pure functions that are easy to
  test. I/O (HTTP, database, browser) is async and kept at the edges.

It's a **single-user modular monolith**. Don't add services, queues, schedulers or a web UI (see
CLAUDE.md §2, "Out of scope").

---

## 2. Setup

Prerequisites: [uv](https://docs.astral.sh/uv/) (recent enough to provide Python 3.15) and Docker.

```bash
uv sync                              # Python 3.15 + all dependencies, including dev tools
docker compose up -d                 # Postgres 16 on localhost:5433
cp .env.example .env                 # defaults match docker-compose
uv run alembic upgrade head          # schema in the `finder` database
uv run playwright install chromium   # optional: JavaScript rendering
uv run pytest -q                     # should be all green
```

Docker creates two databases:

| Database | Used by | Notes |
|---|---|---|
| `finder` | the CLI | Real data. Tests never touch it. |
| `finder_test` | tests marked `db` | **Wiped** at the start of each DB test. |

Use a stable Python 3.15.x: a 3.15 beta crashes greenlet and mypy.

On Windows, both PowerShell and Git Bash work for `uv` commands. Python isn't on PATH by itself,
so always go through `uv run python`.

---

## 3. A tour of the code

ARCHITECTURE.md §2.3 has the full module map. This section covers how the pieces connect.

### 3.1 Entry points

| File | Role |
|---|---|
| `cli/finder.py` | The `finder` command (Typer). Thin: parse options, call `runs.py`, print tables. Heavy modules are imported inside the commands to keep `--help` fast. |
| `finder/runs.py` | Loads `config/`, opens a `Context` (database engine, fetcher, LLM budget), and has one function per stage. `run_everything()` is `finder run`. |
| `finder/pipeline.py` | The stage bodies: `poll_feeds()`, `discover_boards()`, `poll_ats()`, and the `crawl_runs` bookkeeping. |
| `cli/tailor.py` | The `tailor` command. Thin like finder's: database access goes through `_db()`, which turns connection and schema errors into one message. |
| `tailor/make.py` | `make_cv()` (the whole pipeline for one offer), `render_draft()`, `open_providers()` (LLM providers, budget and call logging). |

### 3.2 Two paths into the database

**Structured sources** (feeds and ATS APIs):

```
adapter.fetch_offers()          finder/feeds/*.py, finder/sources/{greenhouse,lever,ashby}.py
  └ parse_*(record) → RawPosting      pure, one per source
  └ build_offer(raw) → Offer          finder/sources/base.py; normalization is schemas/normalize.py
role filter                     offers/roles.py
classify_offers()               finder/eligibility/classifier.py
dedupe_batch() / collapse_clones()    finder/dedupe.py
upsert_offers()                 finder/store.py
```

**Crawled pages**:

```
crawler.py      one site: frontier → fetch → (ATS found? hand the board to poll-ats)
classify.py     posting | listing | other
discovery.py    which links to follow, sitemaps
extract/        cascade over web/extract/: JSON-LD → microdata → page text → LLM, then build_offer()
                then the same role filter → eligibility → dedupe → store as above
```

### 3.3 Every request goes through the fetcher

`web/fetch/fetcher.py` (shared, top level) is the only way out to the network, for every
component: feeds, ATS APIs, robots.txt, sitemaps, crawled pages and the tailor's `--url` all use
it. It enforces the blocklist, robots.txt, rate limits, retries with backoff and `Retry-After`,
and redirect checks, and `blocks.py` detects challenges and login walls. Playwright (`browser.py`)
is driven under the same rules.

Open one with `web.fetch.factory.open_fetcher(settings.fetch, engine=engine)`: with an engine,
robots.txt files and blocked hosts are shared through the `domains` table, so a host the finder
found blocked is blocked for the tailor too. Its settings are `FetchSettings` (`web/config.py`),
nested as `FinderSettings.fetch` and `TailorSettings.fetch`; the env vars keep their `FINDER_`
names.

**Never create your own `httpx` client** to reach a site: it would bypass every rule in
finder/CLAUDE.md §3. Take a `Fetcher` as a constructor argument instead (and in tests, build one
with `make_fetcher`).

### 3.4 Models

- `schemas/offer.py` (top level, shared): Pydantic `Offer`, `Eligibility`, `Salary`, plus the
  `Literal` types (`Verdict`, `RemoteType`, ...) that also define the database CHECK constraints.
- `schemas/posting.py`: `RawPosting`, a posting's fields before normalization, from any source.
  `schemas/normalize.py` holds the pure normalization functions.
- `db/models.py` (top level, shared): SQLAlchemy 2.0 tables for every component. Enumerations are
  `TEXT + CHECK`, not Postgres enums. Engine and sessions are in `db/engine.py`.
- Shared packages (`common/`, `schemas/`, `llm/`, `db/`, `web/`, `candidate/`, `offers/`) never
  import from a component, and components never import each other. `cli/` sits on top: it may
  import everything, and nothing imports it. `tests/test_layering.py` enforces this and lists what
  each package may import.
- `finder/store.py`: converts between rows and models, and handles upserts and merges.

### 3.5 Where the judgment calls are

```bash
grep -rn "DECISION:" cli finder tailor llm db schemas web
```

There are about 40 of these comments. Read the ones in a module before you change it: they explain
behavior that would otherwise look like a bug.

### 3.6 The tailor

```
posting_from_db / posting_from_file     offers/posting.py    (db.convert.row_to_offer)
posting_from_url                        offers/posting_url.py  stored offer, else web.fetch + web.extract
get_analysis()   analyze, cached         offers/analysis.py   keep_verbatim() drops what isn't in the posting
select_facts()   deterministic           tailor/select.py     musts, nice-to-haves, recency, scope
write_content()  tailor_write + 1 retry  tailor/write.py      only given IDs; then drop_invalid(), complete()
validate_draft() deterministic           tailor/validate.py   decides; the LLM review only adds warnings
build_coverage()                         tailor/coverage.py
draft.yaml       owner edits             tailor/draft.py
render()         Typst + page fitting    tailor/render/typst.py
check_pdf()      pypdf read-back         tailor/render/ats_check.py
```

- **The validator is the gate.** `tailor/validate.py` runs on LLM output and on every hand edit.
  Its word lists are data: `tailor/data/tech_terms.txt` (technologies beyond the profile's skills)
  and `tailor/data/verbs.yaml` (verb tiers per scope, folded, in English and Spanish). Number
  parsing (`40 %`, `forty percent`, `2x`, `duplicó`) is in `common/text.py`.
- **Management roles.** `is_management_title()` (`tailor/select.py`) reads the job title. If it isn't a
  management one, `candidate.profile.without_management()` removes roles with `folds_into` and
  management summaries before selection, so the writer never sees them. `draft.yaml` records it in
  `management`, and `index_for()` gives `check`, `render` and `approve` the same view.
- **Profile → index.** `candidate/profile.py` loads `schemas/profile.py`, checks it and builds a
  `ProfileIndex` (facts with their owner, the alias map, recency). Everything downstream takes
  the index.
- **The LLM never sees contact details.** `writer_input()` builds the only payload the writer gets.
  Name, email and links are added by `build_document()` at render time.
- **Typst gets data, not source.** `templates/cv.typ` reads the draft from `sys.inputs` as JSON,
  so text can't inject markup. Don't build Typst source from strings.
- **Storage.** `offers/analysis.py` caches analyses in `offer_analyses`, `tailor/store.py` writes
  `tailored_cvs`, and `db/llm_calls.py` logs LLM calls (with no `crawl_run_id`).

---

## 4. Everyday workflow

### Checks

Run all of these before you consider a change done:

```bash
uv run ruff check --fix .
uv run ruff format .
uv run mypy
uv run pytest -q
```

| Tool | Config (in `pyproject.toml`) |
|---|---|
| ruff | line length 100; rules `E W F I B UP SIM RUF ASYNC PL N`; tests may use magic numbers and Unicode dashes. Markdown isn't formatted. |
| mypy | **strict** on `cli/`, `finder/`, `tailor/`, `llm/`, `db/`, `schemas/`, `web/`, `common/`, `candidate/` and `offers/`, also checks `tests/` and `migrations/`; Pydantic plugin on. `tests/tailor/conftest.py` is excluded (mypy sees two modules named `conftest`); pytest still loads it. |
| pytest | `asyncio_mode = "auto"` (no `@pytest.mark.asyncio` needed); one session event loop. |

### Running parts of the test suite

```bash
uv run pytest tests/test_feeds.py -q            # one file
uv run pytest -k jobicy -q                      # by name
uv run pytest -m "not db" -q                    # without Postgres
uv run pytest tests/tailor -q                   # the tailor only
uv run pytest -x --lf                           # stop at first failure, rerun last failures
```

DB tests **skip** when nothing listens on port 5433. If something does listen but the connection
fails (wrong password, missing database), they **fail**, so a misconfiguration can't hide behind a
skip.

### Trying a change for real

Use a scratch database rather than the owner's real one:

```bash
docker compose exec postgres createdb -U finder finder_scratch
```

Then set `FINDER_DATABASE_URL=postgresql+asyncpg://finder:finder@localhost:5433/finder_scratch` in
your shell and run `uv run alembic upgrade head`. After that you can use any command:

```bash
uv run finder poll-feeds --feed jobicy
uv run finder poll-ats --ats greenhouse --slug gitlab
uv run finder crawl --domain example.com --max-pages 20
uv run finder explain <id>
uv run tailor profile validate --path examples/master.example.yaml
TAILOR_PROFILE_PATH=examples/master.example.yaml uv run tailor make --file posting.txt --company Acme
```

The tailor never writes outside `TAILOR_OUTPUT_DIR` (default `out/`, gitignored). Try it with the
example profile rather than the owner's real one.

Set `FINDER_LOG_LEVEL=DEBUG` and redirect stderr (`2> run.log`) to see every request, skip and
decision as JSON lines.

Real runs are slow on purpose (one request per second per host). Narrow them with `--feed`,
`--slug` or `--domain`, and don't raise rate limits to go faster.

---

## 5. Testing

### Rules

- **Tests never hit the real network or a real LLM.** HTTP is mocked with `respx`, the LLM with
  `FakeLLM`.
- **Time is fake.** Rate limiting and backoff are tested with `FakeClock`, never `sleep`.
- Tests ignore your `.env` and `FINDER_*` environment: an autouse fixture in `tests/conftest.py`
  clears them and points `FINDER_DATABASE_URL` at `finder_test`.
- Every extractor, feed, adapter and eligibility rule has fixture-based tests.

### Helpers (`tests/fakes.py`)

| Helper | Use |
|---|---|
| `make_fetcher(client, clock=None, *, rate, blocklist, max_retries, max_backoff)` | A real `Fetcher` with a fake clock, no jitter and a test User-Agent. |
| `FakeClock` | Moves only when something sleeps on it; `clock.sleeps` records every wait. |
| `make_offer(**overrides)` | A valid, unclassified remote ATS offer; override any field. |
| `FakeLLM(answer)` | An `LLMProvider` that always returns `answer` (a model) or raises it (an exception); `prompts` records what it was asked. |
| `ScriptedLLM({Schema: [answer, ...]})` | One queue of answers (or exceptions) per output schema, for flows that make several different calls. `purposes()` lists what was asked, in order. |
| `load_fixture("feeds/jobicy.json")` | A JSON fixture. |
| `load_page("listing.html")` | An HTML fixture from `tests/fixtures/pages/`. |

### Database fixtures (`tests/conftest.py`)

| Fixture | Gives you |
|---|---|
| `migrated_engine` | An async engine on `finder_test`, wiped and migrated to head. |
| `migrated_database_url` | The same for sync tests (e.g. CLI tests that run their own event loop). |
| `db_engine` | Connected, not migrated. |

Mark DB tests with `@pytest.mark.db`.

The tailor's tests live in `tests/tailor/`. Its `conftest.py` clears `TAILOR_*` variables and adds
`index`, `vocab`, `draft` and `posting` fixtures built from `examples/master.example.yaml`, which is
the tailor's only profile fixture. `tailor_support.py` has builders for valid drafts. Validator tests
are tables of adversarial lines: add a row for each new rule or bug.

### Fixtures

`tests/fixtures/` holds trimmed, real-shaped samples:

```
ats/     greenhouse_jobs.json, lever_postings.json, ashby_job_board.json
feeds/   one per feed (himalayas.json, weworkremotely.xml, hn_*.json, ...)
pages/   posting_jsonld.html, posting_microdata.html, posting_plain.html,
         listing.html, sitemap.xml, cloudflare.html
```

Keep them small: a few records, with the fields that matter and the awkward cases (missing fields,
odd dates, HTML in titles). Don't commit huge files or anyone's personal data.

### Typical HTTP test

```python
import httpx
import respx
from fakes import load_fixture, make_fetcher

from finder.feeds.jobicy import JobicyFeed
from finder.feeds.config import JobicyConfig


async def test_jobicy() -> None:
    with respx.mock() as router:
        router.get("https://jobicy.com/robots.txt").respond(404)  # 404 = allow all
        router.get(url__regex=r"jobicy\.com/api/jobs").respond(
            json=load_fixture("feeds/jobicy.json")
        )
        async with httpx.AsyncClient() as client:
            offers = await JobicyFeed(make_fetcher(client), JobicyConfig()).fetch_offers()
    assert offers[0].feed == "jobicy"
```

The fetcher asks for robots.txt first, so mock it in every HTTP test. `tests/test_feeds.py` has
shared `router` and `client` fixtures that do this.

### Eligibility tests are tables

`tests/test_eligibility_rules.py` holds `(input, expected_verdict, expected_regions)` tables such
as `LOCATIONS`. To fix a wrong verdict, **add the real sentence to the table first**, watch it fail,
then change `rules.py` or `geo.py`. Keep the tricky cases ("LATAM (Brazil only)", "Remote (US &
Canada)", Spanish phrasing, "anywhere" used in a product sentence).

---

## 6. Conventions

### Code

- Python 3.15 features are welcome (PEP 695 generics like `def f[T](...)`, `Self`, `match`).
- `from __future__ import annotations` at the top of every module.
- Pydantic v2 for every schema that crosses a boundary; dataclasses for internal records such as
  `RawPosting`.
- Async throughout the I/O path. A pure function shouldn't become async just because its caller
  is.
- Don't refactor unrelated code in the same change.

### Typing

- `mypy --strict` must pass on `cli/`, `finder/`, `tailor/`, `llm/`, `db/`, `schemas/`, `web/`, `common/`, `candidate/` and `offers/`. No bare `Any` in public signatures unless it's real JSON.
- For an error that only Pylance (VS Code) reports and mypy doesn't, use
  `# pyright: ignore[<rule>]`. A bare `# type: ignore` fails strict mypy as an unused ignore.

### Logging

Use stdlib `logging`; `common/log.py` formats records as JSON. **Every skip, block, retry and LLM
call is logged with a `reason`:**

```python
log.info("skip", extra={"reason": "robots_disallow", "url": url})
```

Use short snake_case reasons; people grep the logs for them.

### Settings

- Finder's settings live in `finder/config.py` (`FinderSettings`, pydantic-settings, `FINDER_`
  prefix, reads `.env`). Get them with `get_settings()`. The LLM settings are `LLMSettings` in
  `llm/config.py` (`FINDER_LLM_` prefix), nested as `FinderSettings.llm`; the database URL is
  `DatabaseSettings` in `db/config.py` (`FINDER_DATABASE_URL`), nested as `FinderSettings.database`;
  the fetch settings (contact email, User-Agent, rate limit, blocking, config folder) are
  `FetchSettings` in `web/config.py`, nested as `FinderSettings.fetch`.
- The tailor's settings are `TailorSettings` in `tailor/config.py` (`TAILOR_` prefix), with the
  same nested `database`, `llm` and `fetch`.
- A new setting also goes in `.env.example` (with no real value) and in the settings table of
  USER_GUIDE.md.
- Secrets are only ever in env vars. Never commit `.env`, never log a secret (`llm_api_key` is a
  `SecretStr`).

### Dependencies

The stack in CLAUDE.md §4 is deliberate. **Ask before adding a dependency** that isn't listed
there. To add one that's approved: `uv add <pkg>` (or `uv add --dev <pkg>`), and commit
`pyproject.toml` and `uv.lock` together.

### Decisions

When you make a judgment call, especially one that trades coverage for precision, write it down
where it happens:

```python
# DECISION: feed offers have no company domain, not even when the feed gives one. ...
```

### Commits and changelog

- Small, focused commits with a message that says why.
- Each milestone or user-visible change gets a short entry in `CHANGELOG.md`.
- Update ARCHITECTURE.md when you change how modules fit together, and USER_GUIDE.md when you
  change something users see (a command, an option, a config file, a setting).

---

## 7. Recipes

### 7.1 Add a job feed

1. **Check that it's allowed.** Read the site's robots.txt and terms. If robots.txt disallows the
   API (as Remotive's does), stop. Note how the terms want to be credited.
2. **Write `finder/feeds/<name>.py`** following `jobicy.py`:
   - a module docstring with the endpoint and the fields used;
   - a pure `parse_job(record) -> RawPosting` (or `None` to skip a record);
   - a `BaseFeed` subclass with `name: ClassVar[str] = "<name>"` and `fetch_offers()`. Use
     `self._collect(urls, records_of, parse_job)` for JSON APIs: one failing query doesn't lose
     the others, and bad records are logged and skipped.
   - `source_url` must be the feed's own page for the offer (credit and link back).
3. **Register it:**
   - `finder/feeds/config.py`: add it to `FeedName`, `FEED_NAMES`, and a field on `FeedsConfig`
     (with its own config model if it takes options);
   - `finder/feeds/__init__.py`: a `case` in `make_feed()`;
   - `cli/finder.py`: the `Feed` enum used by `poll-feeds --feed`;
   - `config/feeds.yaml`: an entry with a comment;
   - `finder/freshness.py`: add it to `UNCHECKABLE_FEEDS` if its offer pages can't be checked for a
     404 (as with Hacker News comments).
4. **Test it:** a trimmed fixture in `tests/fixtures/feeds/` and a test in `tests/test_feeds.py`.
   Check title, company, location, remote type, salary and date mapping.
5. Update USER_GUIDE.md §5 (feeds table) and CHANGELOG.md.

### 7.2 Add an ATS adapter

Workable, SmartRecruiters, Teamtailor, Recruitee and others are already recognized on career pages
and reported as `unsupported-ats: <name>` by `crawl`. `finder stats` and crawl output show which
ones matter most.

1. Confirm the board API is **public and unauthenticated**, and allowed by robots.txt.
2. Write `finder/sources/<ats>.py`: a pure `parse_*()` → `RawPosting`, and a `BaseAtsAdapter`
   subclass implementing `fetch_offers(slug, *, context=None)`. `BaseAtsAdapter._get` already turns
   a 404 into `BoardNotFoundError`, which marks guessed boards as missing.
3. Register it:
   - `finder/seeds.py`: `AtsName` and `ATS_NAMES`;
   - `finder/sources/registry.py`: `ADAPTERS`, plus URL patterns in `_URL_PATTERNS` (board pages
     and API URLs) so links in offers and embeds on career pages are recognized;
   - `cli/finder.py`: the `Ats` enum;
   - `finder/crawl/crawler.py`: remove it from the unsupported-ATS pattern;
   - `finder/sources/boards.py`: check how slugs are guessed for it.
4. Test it: a fixture in `tests/fixtures/ats/`, parsing tests in `tests/test_sources.py`, and URL
   fingerprinting cases (including embed scripts).

### 7.3 Fix a wrong eligibility verdict

1. `uv run finder explain <id>` shows the evidence and which step decided (`structured`/`ats`,
   `rules`, `llm`).
2. Add the real location string or sentence to the right table in
   `tests/test_eligibility_rules.py`. The test should fail.
3. Fix it in the smallest place:
   - an unknown place name → `finder/eligibility/geo.py`;
   - a phrase → `finder/eligibility/rules.py` (English **and** Spanish where it applies);
   - precedence between the steps → `finder/eligibility/classifier.py`.
4. Run the whole eligibility suite: a fix for one case often breaks another. Prefer the reading that
   reduces noise.

If you change the LLM eligibility prompt, bump `PROMPT_VERSION` in `classifier.py`. Earlier
verdicts are cached by prompt version, so without the bump the new prompt never runs on postings
already judged.

### 7.4 Change the database schema

1. Edit `db/models.py`.
2. Generate a migration and **read it**; autogenerate misses CHECK constraint changes and renames:
   ```bash
   uv run alembic revision --autogenerate -m "short description"
   ```
   Name the file like the existing ones: `migrations/versions/YYYYMMDD_NNNN_<slug>.py`.
3. `uv run alembic upgrade head`, then test downgrade and upgrade again.
4. `tests/test_database.py` checks that migrations and models match (no drift) and fails if you
   forgot something.

New `Literal` values in `schemas/offer.py` change CHECK constraints, so they need a migration too.

### 7.5 Add a setting

1. A field on `FinderSettings` in `finder/config.py`, with a default and validation (`Field(ge=...)`).
2. A line in `.env.example`.
3. A row in USER_GUIDE.md §6.
4. A test in `tests/test_config.py` if it has validation or parsing.

### 7.6 Add or change a CLI command

- Commands live in the top-level `cli/` package, one module per component (`cli/finder.py`,
  `cli/tailor.py`). Only `cli/` imports Typer, and no package imports `cli/`
  (`tests/test_layering.py`).
- Keep the command thin: options and printing in `cli/`, work in the component (`runs.py`,
  `pipeline.py`, `tailor/make.py`).
- Import heavy modules inside the command function (`# noqa: PLC0415`).
- Go through `_run()` (database, fetcher and LLM budget) or `cli.errors.run_db()` (database only): they
  turn connection and schema errors into readable messages. Pass `private=True` when a traceback
  could show CV or profile text.
- Exit with code 1 on failure (`cli.errors.fail()` or `typer.Exit(code=EXIT_FAILURE)`).
- Test it in `tests/test_cli.py` (or `tests/tailor/test_tailor_cli.py`) with Typer's `CliRunner`.

### 7.7 Use the LLM for something new

- Go through the `LLMProvider` protocol (`llm/base.py`) and the run's `Budget`; never call
  the `openai` SDK directly. `llm/` is the top-level package shared by every component; it must
  not import from `finder` or any other component (a test enforces this).
- Build a provider with `llm.openai_compat.provider_from_settings(LLMSettings(), on_call, budget)`.
  In finder the settings are `FinderSettings.llm`, in the tailor `TailorSettings.llm`; `on_call`
  is how the call gets recorded.
- The output schema is a Pydantic model. `llm/schema.py` makes it strict-mode compatible:
  every field required, optional ones nullable.
- Put the long static instructions first and the variable text last, so the provider's prefix cache
  hits.
- Log the call with a `purpose` (`extract`, `classify`, `eligibility`, `analyze`,
  `tailor_write`, `tailor_check`). A new one goes in `LLM_PURPOSES` in `db/models.py` with a
  migration, because it's a CHECK constraint (migration `0007` shows how).
- Test with `FakeLLM`: valid answer, invalid answer with retry, budget exhausted.

---

## 8. Gotchas

- **A failure to connect is an `OperationalError`.** asyncpg reports network errors (refused,
  timed out, unknown host) as plain `OSError`. `db.engine.create_engine` turns them, and refused
  logins, into `OperationalError`, so catch that, never `OSError`, which would also catch file
  errors. Use `exc.driver_exception` to see asyncpg's own error (`InvalidPasswordError`, ...).
- **Database URLs name the driver**: `postgresql+asyncpg://...`. Plain `asyncio.run()` is fine on
  every platform.
- **Playwright runs on its own thread** (`web/fetch/browser.py`), on its sync API. It started there
  because psycopg needed a selector loop on Windows; with asyncpg the async API would work too.
- **`fold()` turns newlines into spaces.** `common.text.fold()` lowercases and strips accents
  while keeping offsets, but every newline becomes a space, so line-anchored patterns stop
  matching. Fold line by line when line structure matters (as `crawl/classify.py` does).
- **Cookies are disabled** in the fetcher. Some sites set non-ASCII cookies that crash httpx, and
  the tool only reads public pages anyway.
- **Feed offers have no company domain** on purpose (see the `DECISION` in `build_offer`): feeds
  often list recruiters, and dedupe would otherwise merge unrelated jobs. For the same reason,
  company memory isn't applied to feeds.
- **Absence from a feed proves nothing.** Feeds only show recent jobs, so feed offers are closed by
  404/410 or after 45 days unseen, never because they dropped out of the feed.
- **A poll with errors closes nothing.** Freshness only counts complete polls and crawls.
- **The role filter drops feed offers before storage.** Widening `config/roles.yaml` doesn't bring
  back offers that were already dropped.
- **`alembic upgrade head`**, not `head upgrade`.
- **The tailor's fonts.** The template asks for Arial, then common sans fonts, then Typst's
  bundled ones. Typst's "unknown font family" warnings are filtered out, so the PDF looks slightly
  different on machines without Arial, but it still extracts cleanly.
- **`profile/`, `out/` and `*.pdf` are gitignored** (except PDFs under `tests/`). Never log profile
  or CV text: log IDs, counts and reasons.
- **`finder_test` is wiped** by the test suite. Never point `FINDER_TEST_DATABASE_URL` at real
  data.

---

## 9. Before you submit

- [ ] `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy` and `uv run pytest` all
      pass.
- [ ] New behavior has fixture-based tests; no test touches the network, a real LLM or real time.
- [ ] Nothing weakens the crawling rules (robots.txt, blocklist, rate limits, no evasion, public
      pages only).
- [ ] Every outbound request goes through `Fetcher`.
- [ ] Skips, retries and blocks are logged with a `reason`.
- [ ] Judgment calls carry a `# DECISION:` comment.
- [ ] No new dependency without approval; `uv.lock` committed with `pyproject.toml`.
- [ ] Schema changes have a reviewed Alembic migration.
- [ ] No secrets, `.env` or personal data committed; nothing under `profile/` or `out/`.
- [ ] Components import only shared packages, never each other or `cli`.
- [ ] CHANGELOG.md updated; ARCHITECTURE.md / USER_GUIDE.md updated if structure or user-facing
      behavior changed.
