# User Guide

How to install, run and tune the **finder**: the tool that searches the web for remote jobs open
to candidates in Colombia and keeps the ones worth your time.

For how the code works inside, see [ARCHITECTURE.md](ARCHITECTURE.md). For the rules the tool
follows, see [CLAUDE.md](CLAUDE.md).

---

## Contents

1. [What the tool does](#1-what-the-tool-does)
2. [First-time setup](#2-first-time-setup)
3. [Daily use](#3-daily-use)
4. [Commands in detail](#4-commands-in-detail)
5. [Configuration files](#5-configuration-files)
6. [Settings (`.env`)](#6-settings-env)
7. [Understanding the results](#7-understanding-the-results)
8. [Looking at the data with SQL](#8-looking-at-the-data-with-sql)
9. [Troubleshooting](#9-troubleshooting)
10. [What the tool will never do](#10-what-the-tool-will-never-do)

---

## 1. What the tool does

You don't need to know any company in advance. Each run, the finder:

1. **Reads job feeds** (Himalayas, Get on Board, We Work Remotely, Jobicy, Remote OK, the Hacker
   News "Who is hiring?" thread). These list jobs from thousands of companies.
2. **Discovers job boards**: when an offer links to a Greenhouse, Lever or Ashby board, or a company
   from a feed or from a public directory of remote companies probably has one, the board is
   remembered and its full job list is read later.
3. **Crawls company career pages**, politely, to find offers and the boards behind them.
4. **Keeps only target roles** (titles listed in `config/roles.yaml`).
5. **Decides eligibility** for someone living in Colombia: `eligible`, `ineligible` or `unknown`,
   and keeps the sentence that decided it.
6. **Removes duplicates** (the same job seen in a feed and on its board is stored once).
7. **Closes offers** that disappear.

You then list the good ones with `finder show`.

Everything is stored in a local PostgreSQL database, so every run builds on the previous ones.

---

## 2. First-time setup

You need [uv](https://docs.astral.sh/uv/) and Docker Desktop. All commands are run from the
project folder (`job-offer-tracker`) and work in PowerShell and Git Bash alike.

### 2.1 Install the Python environment

```bash
uv sync
```

### 2.2 Start the database

```bash
docker compose up -d
```

This starts PostgreSQL 16 on port **5433** (not the usual 5432, in case a local Postgres already
uses it). Data lives in a Docker volume, so it survives restarts. Docker Desktop must be running
whenever you use the finder.

### 2.3 Create your settings file

```bash
cp .env.example .env
```

(In PowerShell: `Copy-Item .env.example .env`.)

The defaults already match the database from step 2.2. Two settings are worth filling in now:

| Setting | Why |
|---|---|
| `FINDER_CONTACT_EMAIL` | Added to the User-Agent so site owners can reach you. Polite and recommended. |
| `FINDER_LLM_API_KEY` and `FINDER_LLM_MODEL` | Turns on the LLM fallback (DeepSeek by default). Optional: without them, the tool still works, but offers that the rules can't decide stay `unknown`. |

Never commit `.env`; it is already in `.gitignore`.

### 2.4 Create the database tables

```bash
uv run alembic upgrade head
```

Note the order: `upgrade head`, not `head upgrade`. Run this again after every update of the code;
it does nothing if the schema is already current.

### 2.5 Install the browser (optional)

```bash
uv run playwright install chromium
```

Some career pages only show their content with JavaScript. With Chromium installed, the finder
renders those. If you'd rather not install it, set `FINDER_BROWSER=false` in `.env`.

### 2.6 First run

```bash
uv run finder run
uv run finder show
```

The first run takes around 10 minutes. Most of that time is spent waiting between requests, on
purpose (one request per second per site).

---

## 3. Daily use

The normal routine is two commands, once a day:

```bash
uv run finder run      # collect everything that is due
uv run finder show     # see the eligible offers
```

Then, for any offer that looks interesting:

```bash
uv run finder explain <id>   # why it was judged eligible, and where it came from
```

### Why once a day?

- Feeds refresh slowly (most are cached for an hour or more).
- `finder run` only does what is **due**: boards and sites have their own schedules. Running it
  every ten minutes mostly does nothing.
- The tool discovers thousands of boards and hundreds of sites, but each run only takes a slice of
  them (`FINDER_MAX_BOARDS_PER_RUN`, `FINDER_MAX_SITES_PER_RUN`). Over the first few days, daily
  runs work through all of them. Results grow over that first week.

### Running it automatically

On Windows, Task Scheduler can run it daily. Create a basic task whose action is:

- Program: `uv`
- Arguments: `run finder run`
- Start in: the full path of the project folder

Docker Desktop must be running at that time.

---

## 4. Commands in detail

Every command starts with `uv run finder`. Add `--help` to any command to see its options.

### `finder run`

Does everything that is due, in this order:

| Stage | What it does |
|---|---|
| `feeds` | Polls every enabled feed in `config/feeds.yaml`. |
| `discovery` | Finds new ATS boards and company sites (from stored offers, feed companies and the directory of remote companies). |
| `crawl` | Crawls the company sites that are due. |
| `ats` | Polls your seeded boards and the discovered boards that are due. |
| `freshness` | Closes offers that are gone. |

Each stage prints a one-line summary as it finishes. A stage that fails doesn't stop the
following ones; the command then exits with code 1 so a scheduler can notice.

### `finder show`

Lists stored **open** offers. By default: only `eligible` ones, only target-role titles, newest
first, at most 100.

| Option | Effect |
|---|---|
| `--all` | Include `unknown` and `ineligible` offers too. (`--eligible-only` is the default.) |
| `--any-role` | Include titles outside `config/roles.yaml`. |
| `--since 7d` | Only offers posted (or, without a posting date, first seen) in that window. Use `h`, `d` or `w`: `12h`, `3d`, `2w`. |
| `--limit 20` | Show at most 20 offers. |
| `--format json` | Print everything about each offer as JSON instead of a table (useful to pipe into other tools or save to a file). |

Examples:

```bash
uv run finder show --since 3d
uv run finder show --all --since 7d --limit 50
uv run finder show --format json > offers.json
```

Table columns:

| Column | Meaning |
|---|---|
| `id` | Use it with `finder explain`. |
| `company`, `title` | As published. |
| `remote` | `remote`, `hybrid`, `onsite` or `unknown`. |
| `location` | The location text as published. |
| `eligibility` | The verdict for a candidate in Colombia. |
| `posted` | Posting date, when the source gives one. |
| `source` | The feed or ATS it came from. |
| `url` | The page of the offer. Open it to read and apply. |

### `finder explain <id>`

Shows why an offer got its verdict:

```
offer       Senior Backend Engineer at Acme
page        https://jobs.lever.co/acme/...
apply       https://jobs.lever.co/acme/.../apply
status      open
seen        2026-12-10 to 2026-12-17, posted 2026-12-09
source      lever:acme
extraction  ats

verdict     eligible (confidence 0.90)
decided by  rules on the title and description, or company memory
evidence    We hire anywhere in Latin America.
regions     LATAM
location    Remote
workplace   remote
```

- **evidence** is the exact sentence or field that decided. If it looks wrong, the verdict is
  wrong; see [§9](#wrong-eligibility-verdicts).
- **decided by** says which step decided: the location field, the rules, or the LLM.
- **extraction** says how the offer was read: `ats` (job-board API), `feed`, `jsonld` (structured
  data in the page), `microdata`, or `llm`.
- **company** (when present) shows what the tool has learned about whether the company hires in
  Colombia.

### `finder stats`

A health report, counting only target-role titles:

| Section | What to look at |
|---|---|
| Offers by source | Which feeds and boards actually produce eligible offers, and their eligible rate. |
| Companies with most eligible offers | Companies that hire your profile in Colombia. Good candidates to seed. |
| ATS boards | How many boards were found, how (offer link, feed company, directory, crawl) and their status. |
| Company sites | How many sites are waiting, crawled or blocked. |
| LLM usage | Calls, failures, tokens and estimated cost per purpose. |
| Blocked domains | Sites the tool stopped visiting, and why. |
| Recent runs | What each run fetched, found and closed. |

### `finder poll-feeds [--feed NAME]`

Only the feed stage. `--feed` limits it to one of: `himalayas`, `getonbrd`, `weworkremotely`,
`jobicy`, `remoteok`, `hackernews`.

### `finder discover-boards [--ats NAME]`

Only the discovery stage. Prints how many new boards were found per origin and how many company
sites were added. `--ats` limits it to `greenhouse`, `lever` or `ashby`. Found boards are checked
later by `poll-ats`; a guessed board that doesn't exist is dropped.

### `finder poll-ats [--ats NAME --slug SLUG]`

Without options: polls your seeded boards plus the discovered boards that are due.

With `--ats` and `--slug` (always together): polls that one board now, seeded or not. Handy to try
a company you just heard of:

```bash
uv run finder poll-ats --ats greenhouse --slug gitlab
```

Output columns: `found` (jobs on the board), `new`, `updated`, `eligible`, `unknown`, `off-role`
(dropped by `roles.yaml`), `closed`, and `error`.

### `finder crawl [--domain DOMAIN] [--max-pages N] [--max-depth N]`

Without options: crawls the company sites that are due.

With `--domain`: crawls that site now, even if it isn't due, and keeps every role it finds there.
`--max-pages` and `--max-depth` override the caps (defaults: 200 pages, depth 3).

```bash
uv run finder crawl --domain acme.com --max-pages 50
```

The `note` column says things like `ats: greenhouse:acme` (the site uses a supported ATS, which is
then polled instead of crawled) or `unsupported-ats: workable` (the site uses an ATS the tool can't
read yet).

### `finder seed add <target>`

Adds a favorite to `config/seeds.yaml`. Seeds are polled every run and **keep every title**, not
just target roles. Three forms:

```bash
uv run finder seed add greenhouse:acme                 # ATS and board slug
uv run finder seed add https://jobs.lever.co/acme      # a board URL (ATS detected)
uv run finder seed add acme.com                        # a company domain to crawl
```

Finding a slug: it's the part of the board URL after the host, e.g. `gitlab` in
`boards.greenhouse.io/gitlab`, `acme` in `jobs.lever.co/acme` or `jobs.ashbyhq.com/acme`.

Domains on the blocklist are refused.

---

## 5. Configuration files

All in the `config/` folder. Plain text; edit them with any editor. Changes apply on the next
command.

### `config/roles.yaml`: which titles to keep (tune this first)

```yaml
include:
  - python
  - back end
  - data engineer*
exclude:
  - front end
  - manager
  - junior
```

- A title is kept if it contains an `include` entry and no `exclude` entry. **Exclude wins.**
- Matching ignores case and accents (`desarrollador` matches `Desarrollador`).
- A space also matches a hyphen or nothing: `back end` matches `back-end` and `backend`.
- `*` matches any word ending: `ingenier*` matches `ingeniero` and `ingeniera`;
  `data engineer*` matches `data engineers`.
- An empty `include` list accepts every title not excluded.

Effects: feed and discovered-board offers whose title doesn't match are **not stored at all**.
Offers from seeds and from `crawl --domain` are stored anyway, and `show` hides them unless you
pass `--any-role`.

If `show` misses jobs you would want, add an include entry; if it shows noise, add an exclude
entry. Widening `roles.yaml` only affects future polls, not offers already dropped.

### `config/feeds.yaml`: which feeds to poll

Each feed has `enabled: true|false` plus its own searches:

| Feed | Settings |
|---|---|
| `himalayas` | `country: CO` (only jobs open to Colombia) and a list of `queries`. Each query returns its 20 newest jobs, so more specific queries mean more coverage. |
| `getonbrd` | `categories` (see the URL in the file for the list) and `max_pages`. LATAM-focused. |
| `weworkremotely` | RSS `categories`. |
| `jobicy` | `searches` by `industry` and `geo` (`latam` also returns "anywhere" jobs). |
| `remoteok` | Only `enabled`: it returns the ~100 newest jobs of every kind. |
| `hackernews` | Only `enabled`: reads the latest monthly "Who is hiring?" thread. |

Remotive is deliberately absent: its robots.txt forbids its API.

Feeds ask for credit and a link back: the finder keeps the feed's page as each offer's `url`. Use
feed data for your own search only; don't republish it.

### `config/seeds.yaml`: favorites (optional)

```yaml
ats:
  greenhouse:
    - gitlab
    - slug: globex
      company: Globex Corp
      domain: globex.com
  lever: [initech]
  ashby: [ramp]
domains:
  - example.com
```

A board can be a bare slug, or a mapping with a company name and domain. Lever and Ashby don't give
the company name, so adding `company` gives nicer records.

A seed whose board doesn't exist makes `poll-ats` and `run` report an error (exit code 1) every
time. Remove it when that happens. **Right now `lever: microsoft` is such a seed** (Microsoft has no
Lever board).

### `config/domains.yaml`: per-site overrides

```yaml
example.com:
  rate_limit_per_second: 0.5   # slower than the default 1 request/second
  max_depth: 2
  max_pages: 50
  js_required: true            # always render with the browser
```

A key also sets the rate for its subdomains. Leave it as `{}` if you have nothing to override.

### `config/blocklist.txt`: sites never to touch

One domain per line; subdomains are blocked too; `#` starts a comment. It ships with LinkedIn,
Indeed, Glassdoor and ZipRecruiter. Add any site you never want visited.

---

## 6. Settings (`.env`)

Every setting is an environment variable starting with `FINDER_`. Put them in `.env`;
`.env.example` lists them.

### Database

| Variable | Default | |
|---|---|---|
| `FINDER_DATABASE_URL` | `postgresql+psycopg://finder:finder@localhost:5433/finder` | Matches `docker-compose.yml`. |

### LLM (optional)

| Variable | Default | |
|---|---|---|
| `FINDER_LLM_API_KEY` | empty | Required to enable the LLM. |
| `FINDER_LLM_MODEL` | empty | Required to enable the LLM. Use a model name your provider offers. |
| `FINDER_LLM_BASE_URL` | `https://api.deepseek.com/beta` | Any OpenAI-compatible API works. |
| `FINDER_LLM_STRICT` | `true` | Strict structured output. Set `false` if your provider doesn't support strict tool calls. |
| `FINDER_LLM_MAX_CALLS_PER_RUN` | `500` | Budget. When reached, the LLM is off for the rest of the run and undecided offers stay `unknown`. |
| `FINDER_LLM_PRICE_CACHE_HIT`, `_CACHE_MISS`, `_OUTPUT` | DeepSeek prices | USD per million tokens. Only used for the cost estimate in `stats`. |

The LLM is a last resort. It's used only when a page has no structured data, or when the location
field and rules can't decide eligibility. A posting already judged isn't sent again.

### Crawling

| Variable | Default | |
|---|---|---|
| `FINDER_CONTACT_EMAIL` | empty | Added to the User-Agent. |
| `FINDER_USER_AGENT` | browser-like UA + contact | Replace the whole User-Agent. Don't change it to get past a block (see §10). |
| `FINDER_RATE_LIMIT_PER_SECOND` | `1.0` | Requests per second per site. |
| `FINDER_MAX_CONCURRENCY` | `10` | Requests in flight across all sites. |
| `FINDER_MAX_DEPTH` | `3` | Link depth when crawling a site. |
| `FINDER_MAX_PAGES_PER_DOMAIN` | `200` | Pages per site per run. |
| `FINDER_BLOCK_AFTER_FAILED_RUNS` | `3` | A site that only fails this many runs in a row is blocked. |
| `FINDER_DEPRIORITIZE_AFTER_RUNS` | `5` | Sites with no eligible offers after this many runs are visited less. |
| `FINDER_MAX_BOARDS_PER_RUN` | `900` | How many discovered boards one run polls. |
| `FINDER_MAX_SITES_PER_RUN` | `60` | How many sites one run crawls. |
| `FINDER_DIRECTORY_MAX_PAGES` | `40` | Pages read from the directory of remote companies. |
| `FINDER_BROWSER` | `true` | Render JavaScript pages with Chromium. |

Raising the per-run limits makes runs longer, not faster: the rate limit stays the same.

### Other

| Variable | Default | |
|---|---|---|
| `FINDER_LOG_LEVEL` | `INFO` | `DEBUG` for more detail, `WARNING` for less. |
| `FINDER_CONFIG_DIR` | `config/` | Use another folder of config files. |
| `FINDER_TEST_DATABASE_URL` | `.../finder_test` | Used only by the test suite. This database is wiped by tests: never point it at your real data. |

---

## 7. Understanding the results

### Eligibility verdicts

| Verdict | Meaning | Shown by default? |
|---|---|---|
| `eligible` | Something says a person in Colombia can apply: Colombia, LATAM, Americas, worldwide, "anywhere"... | Yes |
| `unknown` | Remote, but nothing says where from. Often worth a look; the posting may mention it in a way the rules didn't catch. | No (`--all`) |
| `ineligible` | Restricted elsewhere: "US only", "must reside in Spain", "Remote (UK)", on-site outside Colombia, "LATAM (Brazil only)"... | No (`--all`) |

The decision goes in this order, stopping at the first that is sure:

1. **The location field** of the feed, ATS or page ("Remote - LATAM", "US only").
2. **Company memory**: a company known not to hire in Colombia makes its offers ineligible.
3. **Rules** on the title and description, in English and Spanish.
4. **The LLM**, if enabled, which must quote the sentence it relied on.

The tool learns about companies: when an offer gives clear evidence ("we hire in Colombia" or
"US only, no exceptions"), the company is remembered as `confirmed_yes` or `confirmed_no`.

**Confidence** (0 to 1) is how strong the evidence was. A clear "Remote - Colombia" is near 1; an
eligible verdict that rests only on what the company did before is around 0.6.

### Why some offers are missing

- **The title isn't a target role.** Feed offers outside `roles.yaml` are never stored.
- **They're ineligible or unknown.** Try `finder show --all`.
- **They're closed.** `show` lists only open offers.
- **The board or site hasn't been reached yet.** Discovered boards and sites are worked through over
  several daily runs.
- **The site is blocked or forbids crawling** in its robots.txt. See `finder stats`.
- **The company uses an ATS the tool can't read** (Workable, SmartRecruiters, ...). `crawl` notes
  these as `unsupported-ats`.

### When offers are closed

| Source | Closed when |
|---|---|
| ATS boards and crawled listings | Missing from 2 consecutive complete polls, or the page returns 404/410, or its `validThrough` date has passed. |
| Feeds | The offer page returns 404/410, or it hasn't been seen for 45 days. (Feeds only show recent jobs, so disappearing from a feed proves nothing.) |

A poll or crawl that had errors closes nothing.

### How often things are revisited

- Seeded boards: every run.
- Discovered boards with eligible offers: often. Boards without them: less and less often. Boards
  that don't exist: dropped.
- Crawled sites: listings daily, offer pages every 3 days; sites without eligible offers after 3,
  6, 12... up to 30 days.

---

## 8. Looking at the data with SQL

Connect any Postgres client (pgAdmin, DBeaver, psql) with:

| | |
|---|---|
| Host | `localhost` |
| Port | `5433` |
| Database | `finder` |
| User / password | `finder` / `finder` |

Or from a terminal:

```bash
docker compose exec postgres psql -U finder finder
```

Main tables: `offers`, `companies`, `ats_boards`, `domains`, `frontier_urls`, `crawl_runs`,
`llm_calls`. Some useful queries:

```sql
-- Eligible open offers from the last week, newest first
SELECT c.name, o.title, o.eligibility_evidence, o.source_url
FROM offers o LEFT JOIN companies c ON c.id = o.company_id
WHERE o.status = 'open' AND o.eligibility_verdict = 'eligible'
  AND o.first_seen > now() - interval '7 days'
ORDER BY o.first_seen DESC;

-- Companies known to hire in Colombia
SELECT name, domain, colombia_eligibility, eligible_count
FROM companies
WHERE colombia_eligibility = 'confirmed_yes'
ORDER BY eligible_count DESC;

-- Offers with a salary
SELECT title, salary_min, salary_max, salary_currency, salary_period, source_url
FROM offers
WHERE status = 'open' AND eligibility_verdict = 'eligible' AND salary_min IS NOT NULL;
```

Manual corrections:

```sql
-- Unblock a site that was blocked by mistake
UPDATE domains SET status = 'active', consecutive_failed_runs = 0 WHERE domain = 'example.com';

-- Forget what was learned about a company
UPDATE companies SET colombia_eligibility = 'unknown' WHERE domain = 'example.com';
```

Avoid deleting rows: an offer deleted is simply found and judged again on the next run.

---

## 9. Troubleshooting

### "Database unavailable ... Is Postgres running and migrated?"

Docker Desktop isn't running, or the database container is stopped. Start Docker Desktop, then:

```bash
docker compose up -d
```

### "The database schema is out of date"

The code was updated. Run:

```bash
uv run alembic upgrade head
```

### `alembic: error: argument ...: invalid choice: 'head'`

The words were swapped. It's `alembic upgrade head`.

### "No ATS boards are due" / "No sites are due"

Nothing is scheduled right now. Run `finder discover-boards` to find more, add a seed, or use
`poll-ats --ats X --slug Y` / `crawl --domain X` to check one right away.

### A run ends with `failed: lever:microsoft` (or another seed)

A seeded board doesn't exist (404). The rest of the run is fine. Remove the line from
`config/seeds.yaml` to stop the error.

### `show` says "No offers."

It also prints what to try: `--all` to include unknown and ineligible offers, `--any-role` to
include other titles. On a brand-new database, run `finder run` first.

### Wrong eligibility verdicts

1. Run `finder explain <id>` and read the **evidence** line.
2. If the evidence is the wrong sentence, the rule that matched it needs fixing. The rules are in
   `finder/eligibility/rules.py` (phrases) and `finder/eligibility/geo.py` (place names); add the
   sentence to the tables in `tests/test_eligibility_rules.py` first, so the fix stays fixed.
3. If a whole company is wrong, reset its memory (see [§8](#8-looking-at-the-data-with-sql)).

### A site I care about shows up under "Blocked domains"

It showed a CAPTCHA, a Cloudflare/JavaScript challenge or a login wall, or failed three runs in a
row. The tool won't try to get around that. If it was a temporary outage, unblock it with the SQL
in §8. If it's a real challenge, read that company's jobs in your browser, or check whether it uses
a supported ATS and seed the board instead.

### Runs are slow

That's mostly the 1 request/second per site limit, by design. Lower
`FINDER_MAX_BOARDS_PER_RUN` / `FINDER_MAX_SITES_PER_RUN` for shorter runs (discovery then takes
more days), or disable feeds you don't need.

### Reading the logs

Logs are JSON lines on stderr. Every skip, retry, block and LLM call has a `reason` field. To keep
a run's log:

```bash
uv run finder run 2> run.log
```

Set `FINDER_LOG_LEVEL=DEBUG` for more detail.

### Exit codes

`0` means everything worked; `1` means something failed (a feed, a board, a site, bad config) and
the output says what. Useful for schedulers.

---

## 10. What the tool will never do

These rules are fixed. There are no settings to turn them off:

- **Ignore robots.txt.** If a site forbids a page, it is skipped, and the skip is logged.
- **Get around blocks.** No proxies, no disguised browsers, no CAPTCHA solving. A challenge or login
  wall stops crawling of that site. Changing the User-Agent to get past a block counts as getting
  around it.
- **Log in anywhere.** Public pages only.
- **Collect personal data** beyond what's in the job posting itself.
- **Visit blocklisted sites** (LinkedIn, Indeed, Glassdoor, ZipRecruiter, plus anything you add).

The finder also doesn't rank offers, tailor your CV or apply. Those are separate components of the
larger system.
