# Changelog

# Shared packages

## One LLM call log, one CLI error helper, rules for the next components (2026-12-18)

- **Run `uv run alembic upgrade head`.** Migration `0007` renames the LLM purpose `tailor_analyze` to
  `analyze`, since offer analysis is shared. Logged calls are renamed too; cached analyses stay
  valid.
- `db.llm_calls.record_llm_call()` replaces the finder's and the tailor's own copies. `db` may now
  import `llm` (which imports nothing of ours).
- `cli/errors.py` has `fail()` and `run_db()`, used by every command. Both commands now explain an
  unreachable database and an old schema in the same words. Other database errors keep their
  traceback in `finder`, and show only the error's name in `tailor`, whose values are CV text.
- `tests/test_layering.py` covers the scorer, tracker and applier before they exist.

## `offers`: reading stored offers and postings (2026-12-18)

- New top-level package with what the scorer, tracker and applier need to read offers:
  - `queries.py`: `query_offers()` (was in `finder/store.py`);
  - `roles.py`: the target-role title filter (was `finder/roles.py`);
  - `posting.py`, `posting_url.py`: a posting from the database, a file or a URL (were
    `tailor/offer.py`, `tailor/offer_url.py`);
  - `analysis.py`: what a posting asks for, with its cache in `offer_analyses` (was
    `tailor/analyze.py` and parts of `tailor/store.py` and `tailor/make.py`).
- Writing offers stays in `finder/store.py`. Behavior is unchanged, and cached analyses stay valid.

## `candidate`: reading the master profile (2026-12-18)

- `tailor/profile.py` → `candidate/profile.py`: loading, checks and the skill/alias index.
  `match_requirements()` (which profile skills an offer asks for) moved from `tailor/select.py` to
  `candidate/match.py`. The scorer needs both.
- `candidate` imports only `common` and `schemas`: no database, network or LLM. Choosing facts for a
  CV stays in `tailor/select.py`. Behavior is unchanged.

## `common`: text helpers and logging (2026-12-18)

- `tailor/text.py` → `common/text.py`, and `finder/log.py` → `common/log.py`. Every component can
  use them; `common` imports nothing of ours.
- `fold()` existed twice (finder and tailor, identical). There is one now, in `common.text`.
- The tailor's plain log format is `common.log.configure_plain_logging()`. Both commands log exactly
  as before.

# CLI (shared)

## Extracted from the components (2026-12-18)

- The command-line apps moved to a top-level `cli/` package: `finder/cli.py` → `cli/finder.py`,
  `tailor/cli.py` → `cli/tailor.py`. The `finder` and `tailor` commands and their options are
  unchanged.
- `cli/` is the top layer: it may import every component and shared package, and nothing imports
  it. It's the only package that imports Typer. `tests/test_layering.py` checks both.

# Tailor

## CV lines are written for the offer, not copied (2026-12-19)

- The writer mostly pasted the profile's facts. Its prompt now says how to tailor: stress what the
  offer asks for, reword every line, merge facts, keep results, and add nothing.
- New warnings `copied` (a line almost word for word from its facts) and `padded` (a line clearly
  longer than its facts). Both get the writer's one retry, and `tailor check` shows them.
- The retry now includes the previous answer; before, the LLM got a list of paths into an answer it
  couldn't see.

## Management roles only for management offers (2026-12-19)

- Profile: `folds_into` on a role and `management: true` on a summary. When the job title isn't a
  management one, the role and the summary are left out before the writer sees anything, and the role
  named in `folds_into` runs to the left-out role's end date.
- `profile validate` only allows it between back-to-back roles at the same company.
- `tailor make --management/--no-management` overrides the title check. `draft.yaml` records the choice,
  so `check`, `render` and `approve` use the same view. Older drafts behave as before.

## Milestone 7 — URL input (2026-12-18)

- `tailor make --url URL`. A URL the finder already stored (tracking parameters ignored) is read
  from `offers`, so the CV is linked to that offer. Any other page is fetched once through the
  shared `web/` package, under the same rules as the finder: robots.txt, blocklist, rate limit,
  and hosts the finder found blocked are refused.
- The page is read from its JSON-LD or microdata, then its `<h1>` and text, then the LLM (purpose
  `extract`, logged and counted against `TAILOR_MAX_LLM_CALLS`). The company never comes from the
  site's name, which on ATS-hosted pages is the ATS. `--company` and `--title` override the page.
- Pages that need JavaScript, listings and very short pages are refused, with a hint to use
  `--file`.

## Milestone 7 — Cover note (2026-12-18)

- `tailor make --cover-note` also writes `cover_note.md`: 120–180 words, each paragraph with its
  source fact IDs, checked by the same validator as the CV. Paragraphs that fail are dropped and
  listed in `coverage.md`.

# Web (shared)

## Extracted from finder (2026-12-18)

- The fetcher and the posting extractors moved from `finder` to the top-level `web/` package, so
  every component reads web pages under the same rules:
  - `web/fetch/`: `fetcher.py`, `robots.py`, `ratelimit.py`, `blocklist.py`, `blocks.py`,
    `browser.py`, `state.py`, `domains.py` (were in `finder/crawl/`), and `factory.py` with
    `open_fetcher()` (was in `finder/pipeline.py`).
  - `web/page.py` (was `finder/crawl/page.py`).
  - `web/extract/`: `jsonld.py`, `microdata.py`, `llm.py` (were in `finder/extract/`), and
    `structured.py` with `structured_postings()` (was in the cascade).
  - `web/config.py`: `FetchSettings`, nested as `FinderSettings.fetch` (`contact_email`,
    `user_agent`, `rate_limit_per_second`, `block_after_failed_runs` moved there). The env vars
    are unchanged.
- Moved with them, because the extractors need them: `finder/normalize.py` → `schemas/normalize.py`,
  `RawPosting` → `schemas/posting.py`, `StructuredLocation` → `web/extract/jsonld.py`.
- Stays in finder: the crawler, frontier, discovery, page classification and the extraction
  cascade. `page_location()` moved to `finder/extract/location.py`, since it uses finder's place
  names.
- `tests/test_layering.py`: `web` may import `db`, `schemas` and `llm`, and no component.
- Finder's behavior is unchanged.

## Milestone 6 — Spanish and polish (2026-12-18)

- Spanish headings, skill categories, levels and dates (`mar. 2022 – actualidad`). The writer is told
  to use Colombian professional Spanish and to keep technology names in English.
- `tailor_check` (on by default, `--no-review` to skip) adds `may_overstate` warnings. It never
  clears an error, and when it fails the draft is kept with a `review_skipped` warning.
  `tailor check --llm` runs it on a hand-edited draft.
- Page fitting: projects go first, then bullets from older roles, then the last bullet of the longest
  role. Every role keeps at least one bullet, and the font never goes below 10 pt or the margins
  below 1.5 cm. What was dropped is reported.

## Milestone 5 — Storage and workflow (2026-12-18)

- `tailored_cvs` table (migration `0006`): offer, company, title, language, output folder, profile
  hash, analysis, draft, coverage, PDF path, hash of the rendered draft, status `draft | approved`,
  LLM cost.
- `tailor approve` needs a valid draft, an existing PDF, and a PDF rendered from the draft as it is
  now. Editing and rendering again resets the status to `draft`. Nothing is sent anywhere.
- `tailor list [--status]` and `tailor open <offer_id> [--no-launch]`.

## Milestone 4 — Generation (2026-12-18)

- `tailor make <offer_id> | --file posting.txt --company ...`: analyze, select, write, validate,
  coverage, then render if the draft is valid.
- **Shared change:** `row_to_offer`, `row_eligibility` and `OFFER_COLUMNS` moved from
  `finder/store.py` to `db/convert.py`. `finder` imports them from there, and its behavior is
  unchanged.
- **Shared change:** `schemas/analysis.py` (`OfferAnalysis`). Requirements and keywords that aren't
  in the posting are dropped.
- **Shared change:** the `offer_analyses` table and the `tailor_analyze`, `tailor_write` and
  `tailor_check` purposes in `llm_calls` (migration `0005`). Analyses are cached by a hash of
  title, description and prompt version.
- Selection is deterministic (musts, then nice-to-haves, recency, scope; at most 24 or 40 facts) and
  always keeps the 3 most recent roles. The writer gets no contact details and may only cite the
  IDs it was given. It gets one retry with the error list. Lines that still fail are dropped, and
  a missing recent role is filled with its facts word for word.
- `coverage.md`: each requirement is covered (with the line), partial or gap; gaps on musts first.
- `TAILOR_MAX_LLM_CALLS` caps requests per command; every call is logged in `llm_calls`.

## Milestone 3 — Validator (2026-12-18)

- Errors: missing or unknown sources, a source not given to the writer, a bullet citing another
  role's facts, a wrong role title, invented numbers (also written as words, in English or
  Spanish), technologies not in the profile or not in the cited facts, a verb stronger than the
  facts' scope, unknown company, school or certification names.
- Warnings: bullets over 220 characters, a repeated opening verb, over the page limit, a missing
  recent role, a cover note outside 120–180 words.
- `tailor check <draft.yaml>` exits 1 on errors. The tests are tables of adversarial lines.

## Milestone 2 — Rendering (2026-12-18)

- `Draft` model with a YAML round-trip. `draft.yaml` is meant to be edited by hand.
- Typst template: one column, standard headings, sans font at 10.5 pt, plain-text contact details.
  The draft goes in as JSON, so `#`, `*`, `_`, `$` and `@` in the text are printed as written.
- ATS check: reads the PDF back with pypdf. It fails on a missing name, email, heading or company,
  dates far from their role, more than 2 pages, or garbled glyphs. It also lists which offer
  keywords were found.
- `tailor render <draft.yaml>` writes `cv.pdf` and `<Name>_<Surname>_CV_<Company>.pdf`.
- New dependencies: `typst`, `pypdf`.

## Milestone 1 — Skeleton and profile (2026-12-18)

- `.gitignore`: `profile/`, `out/` and `*.pdf` (except under `tests/`).
- `TailorSettings` (`TAILOR_*`), the `tailor` script, and strict mypy on `tailor`.
- **Shared change:** `schemas/profile.py`, the master profile schema (`extra="forbid"`).
- `tailor profile validate` checks IDs, skill references, dates, and that the numbers in each fact
  match its metrics. It warns about facts with no skills and skills no fact uses.
  `tailor profile stats` prints counts. Errors show where they are, never the value.
- `examples/master.example.yaml`: a fictional profile with 4 roles, 27 facts and 38 skills. Tests
  use it.
- `tests/test_layering.py`: components don't import each other, and shared packages import no
  component.

# Database and schemas (shared)

## asyncpg instead of psycopg (2026-12-18)

- The database driver is now **asyncpg**; psycopg is no longer a dependency. Database URLs name
  it: `postgresql+asyncpg://...`. **Change `FINDER_DATABASE_URL` in your `.env`** (and
  `FINDER_TEST_DATABASE_URL` if you set it).
- `db/aio.py` is gone. psycopg's async mode needed a selector event loop on Windows; asyncpg runs on
  the default one, so the CLIs, Alembic and tests use plain `asyncio.run()`.
- `db.engine.create_engine` turns every failure to connect (server down, unknown host, wrong
  password or database) into `OperationalError`, as psycopg did: asyncpg reports network errors as
  plain `OSError`. The connect timeout (10 s) is now asyncpg's `timeout`.
- `finder` recognizes an out-of-date schema by SQLSTATE (`42P01`, `42703`) instead of psycopg's
  class names, and a wrong password now gets the "Database unavailable" message instead of a
  traceback. `tailor` names asyncpg's own error class.
- Behavior is otherwise unchanged; no migration.

## Extracted from finder (2026-12-18)

- `finder/models/` is split into two top-level packages that every component can use:
  - `schemas/`: the Pydantic `Offer`, `Eligibility`, `Salary` and their `Literal` types (was
    `finder/models/offer.py`).
  - `db/`: `models.py` with every table (was `finder/models/database.py`), `engine.py` with
    `create_engine()` and `session_scope()`, `config.py` with `DatabaseSettings`, and `aio.py` (was
    `finder/aio.py`).
- The tables and migrations are unchanged; `migrations/env.py` now depends only on `db`.
- `FINDER_DATABASE_URL` is unchanged. In finder it's reached as `FinderSettings.database.url` (was
  `database_url`).
- `tests/test_layering.py` checks that `db`, `schemas` and `llm` import no component, and that
  `schemas` and `llm` import no other shared package (`db` may import `schemas`). It replaces the
  `llm`-only check.
- Finder's behavior is unchanged.

# LLM (shared)

## Extracted from finder (2026-12-17)

- The LLM layer moved from `finder/llm/` to the top-level `llm/` package so every component can use
  it. It imports nothing from `finder`; a test enforces that.
- `llm/config.py` holds `LLMSettings`. The env vars are unchanged (`FINDER_LLM_*`), so existing
  `.env` files keep working. In finder they're reached as `FinderSettings.llm` (was
  `Settings.llm_*`).
- Finder's settings class is renamed `Settings` → `FinderSettings`, so it can't be mistaken for
  system-wide settings.
- `provider_from_settings()` takes `LLMSettings` plus a `max_concurrency` keyword (finder passes
  `FINDER_MAX_CONCURRENCY`, as before).
- `Prompt.purpose` is now any string, so each component names its own. The `llm_calls.purpose`
  check constraint still limits the values; a new purpose needs a migration.
- Finder's behavior is unchanged.

# Finder

## Milestone 9 — Playwright escalation (2026-12-17)

- Career and posting pages with no structured data, no ATS and under 500 characters of text are
  rendered in headless Chromium. If that helps, the domain is remembered as `js_required`.
- The browser follows the same robots.txt, blocklist, rate limit and blocking rules, also for the
  requests a page makes itself. Loading a page counts as one request for the rate limit.
- Needs `uv run playwright install chromium`; without it those pages are skipped. `FINDER_BROWSER=false`
  turns it off.

## Milestone 8 — Freshness and yield stats (2026-12-17)

- `finder run`: feeds, discovery, crawl, ATS boards and freshness, each taking only what is due.
- Offers close after missing from two complete listings in a row, on 404/410, when `validThrough` passes, or after
  45 days unseen. Pages of eligible feed offers are checked every 3 days.
- Boards and sites without eligible offers are visited less and less often.
- `finder stats` and `finder explain <id>`.

## Milestone 7 — Extraction cascade (2026-12-17)

- `finder/extract/`: JSON-LD (including `@graph` and malformed JSON), microdata, page title and text,
  then the LLM. An LLM title that isn't on the page is rejected.
- Page classification: heuristics first, the LLM only for ambiguous pages.
- Eligibility: "anywhere" and "worldwide" in sentences about the product no longer count.

## Milestone 6 — Crawler core (2026-12-17)

- `finder crawl [--domain X]`: career pages, usual paths and sitemaps, in English and Spanish, with a
  frontier in Postgres. Links to other roles aren't fetched.
- A career page that uses Greenhouse, Lever or Ashby is handed to `poll-ats`.
- CAPTCHAs, challenges and login walls block the host at once; three failed runs in a row do too.
- robots.txt is stored between runs. `domains.yaml` now applies depth, page cap and `js_required`, and
  its rates cover subdomains. Cookies are not kept.

## Milestone 5 — Board discovery (2026-12-17)

- `finder discover-boards`: ATS links in stored offers, and likely slugs of companies seen in feeds and
  in the `remoteintech/remote-jobs` directory. `poll-ats` checks the guesses, up to
  `FINDER_MAX_BOARDS_PER_RUN` per run.
- Common Crawl is not used: its robots.txt disallows everything.
- The same job posted once per city is stored once (one live board went from 541 offers to 14).
- Migration `0004`: `ats_boards`, crawl schedule, `offers.source_key`.
- Tests no longer read the owner's database.

## Milestone 4 — Job feeds and role filter (2026-12-17)

- Scope change: the tool now finds offers at companies you haven't heard of. `seeds.yaml` is optional.
- `finder poll-feeds [--feed X]`: Himalayas, Get on Board, We Work Remotely, Jobicy, Remote OK and
  Hacker News "Who is hiring?" (`finder/feeds/`, configured in `config/feeds.yaml`). Offers keep the
  feed's name and link back to its page, as their terms ask.
- `config/roles.yaml`: yes/no filter on titles. Feed offers outside it aren't stored; `show` hides
  the rest unless `--any-role`.
- Not included: Remotive (its robots.txt disallows `/api/`).
- We Work Remotely labels imported postings "Anywhere in the World" and puts the real location in a
  "Headquarters" line. That line now wins, which removed most false positives from this feed.
- Eligibility: a bare "worldwide" location loses to an explicit limit in the text; a "Headquarters:"
  line is not a hiring area; "Central/South America" and "some countries in South America" parse.
- robots.txt is now matched as RFC 9309 says (longest match, wildcards, merged groups). Python's
  built-in parser took the first match and read `*` literally, so it allowed disallowed URLs.
- Migration `0003`: `offers.feed`.

## Milestone 3 — Eligibility (2026-12-17)

- `finder/eligibility/`: every polled offer now gets a verdict, confidence, regions and verbatim
  evidence. Order: ATS/JSON-LD location → company memory → rules (English and Spanish) → LLM, only
  when still unknown or contradictory. The default `finder show` view is no longer empty.
  - `geo.py`: countries, regions, common cities and US states → ISO codes / region tokens. Handles
    "LATAM (Brazil only)", "anywhere except …", "anywhere in the US", "Denver, CO" vs "Bogotá, CO".
  - `rules.py`: a place in the description counts only next to a hiring phrase, so headquarters,
    customers, time zones, pay-range notices and "work from anywhere 4 weeks a year" don't.
  - `classifier.py`: precedence, company memory, the LLM prompt, and acceptance of LLM answers: the
    quoted evidence must really be in the posting and confidence at least 0.6, else `unknown`.
- Company memory: `confirmed_yes` needs one posting open to Colombia/LATAM by name; `confirmed_no`
  needs an explicit company-wide statement ("we are unable to hire outside the US"), never just a
  US-only posting. LLM verdicts don't feed it.
- On-site/hybrid roles in Colombia are stored as `unknown` (visible with `show --all`).
- `finder/llm/`: provider interface, OpenAI-compatible implementation (strict tool calls or JSON
  mode, one retry with the validation error, per-run budget, cost estimate) and the Pydantic →
  strict-schema converter. A rejected key, missing balance or unknown model turns the LLM off for the
  rest of the run. DeepSeek's default thinking mode is disabled. Without `FINDER_LLM_API_KEY` and
  `FINDER_LLM_MODEL` the LLM step is skipped.
- LLM calls are logged in `llm_calls`. A stored LLM verdict is reused while the posting is unchanged
  (`offers.content_hash`), so re-polling doesn't pay again.
- Merge: re-polling an edited posting also replaces its eligibility; before, an old known verdict
  survived a newer `unknown`.
- `poll-ats` prints eligible and unknown counts per board; `crawl_runs` records `offers_eligible`
  and `llm_calls_count`.
- New optional settings `FINDER_LLM_PRICE_CACHE_HIT|CACHE_MISS|OUTPUT` (USD per million tokens) for
  the cost estimate. Dependency: `openai`. No migration needed.
- Tests: 362 in all. The rules were also checked by hand, without an LLM, on live boards
  (gitlab, palantir, ramp, supabase, posthog, canonical, jobgether, grafanalabs, mozilla). The LLM
  client has only been tested against a fake, not the real DeepSeek API. Ruff and mypy clean.

## Milestone 2 fixes (2026-12-11)

- Titles: a trailing or parenthesized segment is stripped only when it is *entirely* a location
  ("Remote, US & Canada"), not when it merely contains a location word ("Global Payments",
  "US Expansion"). Before, those postings shared a dedupe fingerprint and merged into one.
- Seniority: "Semi Senior" / "SSR" → `mid` (the LATAM level below senior). All level words are
  removed from the title and the highest-precedence one kept ("Senior Staff Engineer" →
  `engineer`, `staff`).
- Salary text: amounts with cents parse (`$120,000.00`, `8.000.000,00`). Implausible ranges are
  skipped: per-period minimum amounts, and perk words (stipend, budget, signing, …) in the
  range's own sentence unless a pay word is there too.
- robots.txt: concurrent lookups for one site share a single fetch; redirects are followed by
  hand with the blocklist checked on every hop (a redirect into the blocklist = disallow all).
- Merge: a re-poll of the same URL from the same kind of source fully replaces the stored record,
  so fields removed from a posting (e.g. salary) are removed in the DB too.
- Migration `0002`: the `show` index now matches the query's sort order
  (`date_posted DESC NULLS LAST, first_seen DESC, id`).
- Tests: 200 (28 new). Ruff and mypy clean on Python 3.15.2.

## Milestone 2 — ATS adapters (2026-12-10)

- Adapters for the public Greenhouse, Lever and Ashby board APIs (`finder/sources/`), behind a
  shared `SourceAdapter` protocol. Pure record→`Offer` mapping, with fixture-tested parsing.
  Malformed records are skipped and logged; a 404 board raises `BoardNotFoundError`. Unlisted
  Ashby jobs are skipped.
- `finder/sources/registry.py`: adapter lookup plus ATS URL fingerprinting
  (`jobs.lever.co/<slug>`, `boards.greenhouse.io/embed/job_board?for=<slug>`, ...). HTML/widget
  fingerprinting is milestone 4.
- `finder/normalize.py`: titles (seniority split, location suffixes removed), HTML→text,
  canonical URLs (tracking params dropped; `gh_jid` kept), remote type, employment type,
  structured and text salary ranges (a bare `$` is not assumed to be USD), dates, company/domain.
- `finder/dedupe.py`: stable id from the canonical URL, a secondary fingerprint, and merge
  precedence ats > jsonld > microdata > llm (newer wins on ties). Until eligibility yields
  regions, `location_raw` stands in for them in the fingerprint, so same-title postings in
  different locations stay separate.
- `finder/store.py`: dedupe-aware upsert (canonical URL, then fingerprint), company rows per
  board, and the `show` query.
- Polite fetching was needed now because §3's fixed rules apply to API hosts too:
  `finder/crawl/{blocklist,robots,ratelimit,fetcher}.py`. Blocklist and robots.txt are checked
  on every redirect hop. Rate limit is per host with `Crawl-delay` and `domains.yaml`
  `rate_limit_per_second` overrides. Backoff with jitter on 429/503 and network errors, honoring
  `Retry-After` (up to 60 s; a longer one gives up for this run). The robots cache is in memory
  for now; milestone 4 persists it and adds cross-run `blocked` status.
- `finder/pipeline.py`: `poll_ats` fetches boards concurrently (global cap), writes each board in
  its own transaction, and records a `crawl_runs` row (`failed` only when every board failed).
- CLI: `poll-ats` (all seeds or `--ats/--slug`; exit 1 if any board failed), `seed add`
  (domain, `ats:slug` or a board URL; refuses blocklisted domains, keeps the header comments in
  `seeds.yaml`), `show` (`--all`, `--since 12h|7d|2w` on posting date else first-seen,
  `--format json`, `--limit`). Seeds may give a company name and domain per board.
- Eligibility is not classified yet: every offer is stored as `unknown` (method `ats`,
  confidence 0), so the default `show` view stays empty until milestone 3. Use `show --all`.
- Not yet: closing offers missing from feeds and yield stats (milestone 6).
- Dependencies: `httpx`, `selectolax` (lexbor backend); dev: `respx`.
- Tests: 172 in all (normalization tables, dedupe, seeds, fetcher with fake clock, adapters on
  fixtures, store/pipeline/CLI against Postgres). Checked once by hand against live boards
  (greenhouse:gitlab, lever:palantir, ashby:ramp: 705 offers, no record skipped). Ruff and mypy
  clean.

## Milestone 1 — Skeleton (2026-11-27)

- uv project on Python 3.15 (`finder/` package at repo root), ruff + mypy (strict on `finder/`),
  pytest + pytest-asyncio.
- `docker-compose.yml`: Postgres 16 with a named volume; an init script creates `finder_test`.
- `finder/config.py`: pydantic-settings, `FINDER_` env vars, crawl defaults from §3, browser-like
  User-Agent plus contact token. `.env.example` lists every variable.
- `finder/models/offer.py`: `Offer`, `Eligibility`, `Salary` as in §6, plus range/ISO checks.
- `finder/models/database.py`: full schema for `offers` (flat eligibility/salary columns),
  `frontier_urls`, `domains`, `companies`, `crawl_runs`, `llm_calls`. Enumerations are TEXT + CHECK.
- Alembic (async) baseline migration `0001`.
- `finder/log.py`: JSON log formatter. `finder/aio.py`: selector event loop on Windows (psycopg
  async does not support the Proactor loop).
- `finder` CLI stub with every §8 command; each one exits with code 3, "not implemented yet".
- `config/blocklist.txt` with the starter entries; empty `domains.yaml` and `seeds.yaml` templates.
- Tests: config, models, CLI, logging, offline migration SQL; DB tests (`-m db`) apply the
  migration, check there's no drift against the models, check that downgrade works and that CHECK
  constraints are enforced. They skip only when nothing listens on the test DB port; any other
  connection error (e.g. bad password, wrong server) fails them.
- Docker Postgres is published on host port **5433** (5432 is taken by a native PostgreSQL service
  on the dev machine); default URLs updated to match.
- SQLAlchemy pinned to `>=2.1,<2.2`; PyYAML added (for `seeds.yaml` / `domains.yaml`, milestone 2).
- Verified against Postgres 16 in Docker: all 44 tests pass, ruff and mypy clean.
