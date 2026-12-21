# Tailor — CLAUDE.md

Rules for building `tailor/`: one job offer + the owner's master profile → a tailored, ATS-friendly CV.
The root `CLAUDE.md` (shared stack and rules) applies too. Where they differ, this file wins for code in `tailor/`.

## 1. Goal

Get to a usable version fast: a correct, good-looking CV for one offer in under a minute beats a clever, unfinished system.

**Tailored, never invented.** The tailor selects, reorders, emphasizes and rephrases what the master profile says. It never adds an employer, title, date, metric, technology or responsibility the profile doesn't contain.

**On demand.** A CV is made only when the owner asks for one offer, and the owner reviews it before it's final.

**Out of scope:** scoring offers, applying, auto-generating CVs for new offers, a web UI, and cover letters until milestone 7.

## 2. Truthfulness rules (no flags to bypass these)

1. Every CV line carries the IDs of the profile facts it comes from. A line with no source is invalid.
2. The deterministic validator (§6.4) decides. An LLM check may add warnings, never clear an error.
3. The offer's wording for a skill is used only through an `alias` in the profile. Otherwise the profile's term is used, or the requirement stays a gap.
4. Gaps stay gaps: they go in the coverage report, never into the CV.
5. The LLM never sees contact details. Those are added at render time.
6. **Owner's exception:** for a non-management offer, a role with `folds_into` is left out and the role it names runs to its end date. It only joins back-to-back roles at one company, and only when the owner marked it in the profile.

## 3. Fitting into the repo

Shared packages: `db/` (every table in `db/models.py`, `create_engine`/`session_scope`, `DatabaseSettings`), `schemas/` (shared Pydantic models), `llm/` (provider layer), `web/` (fetching and reading web pages under the crawling rules), `candidate/` (profile loading, index, requirement matching), `offers/` (postings and their analysis), `common/` (text helpers, logging). One Alembic history in `migrations/`. `tests/test_layering.py` enforces the import rules.

**Imports.** `tailor` imports from the shared packages above only. **Never from `finder`.** Extend `tests/test_layering.py` so components don't import each other (`tailor` ↛ `finder`, `finder` ↛ `tailor`). Shared packages never import `tailor`.

**What moves to shared packages** (the only changes allowed outside `tailor/`; name them in the commit):
- `row_to_offer` moves from `finder/store.py` to `db/convert.py`, together with what it uses, made public since another package imports them: `_row_eligibility` → `row_eligibility`, `_OFFER_COLUMNS` → `OFFER_COLUMNS`. It only needs `db` and `schemas`. `finder.store` imports them from there (`load_llm_verdicts` uses `row_eligibility` too); finder's behavior doesn't change.
- `fold` (case- and accent-insensitive text) and the other text helpers are in `common/text.py`.
- The **master profile** schema goes in `schemas/profile.py`, because the scorer will read the same profile. `OfferAnalysis` (§6.1) goes in `schemas/analysis.py` for the same reason. `Draft` and everything about rendering stay in `tailor/`.
- New tables go in `db/models.py` (§9, milestones 4 and 5) with a migration. Because they're in `db.models.Base`, `migrations/env.py` and the drift test in `tests/test_database.py` already see them.
- Add the purposes `analyze` (shared: `offers/analysis.py`), `tailor_write` and `tailor_check` (all ≤ 16 chars) to `LLM_PURPOSES` in `db/models.py`, with a migration: `llm_calls.purpose` has a CHECK constraint.

**Settings.** `tailor/config.py`: `TailorSettings` (prefix `TAILOR_`), built like `FinderSettings`:
- `database: DatabaseSettings` (from `FINDER_DATABASE_URL`)
- `llm: LLMSettings` (from `FINDER_LLM_*`)
- `profile_path` (default `profile/master.yaml`)
- `output_dir` (default `out/`)
- `write_model` (optional: a stronger model for the writing step only)
- `max_llm_calls` (default 20 per command)

Add the new variables to `.env.example`.

**LLM calls.**
- Build the provider with `provider_from_settings(settings.llm, on_call=..., max_concurrency=2)`.
- For `write_model`, build a second provider from `settings.llm.model_copy(update={"model": write_model})`.
- Record each call with `db.llm_calls.record_llm_call(session, call)`.

**Packaging** (`pyproject.toml`):
- add `"tailor"` to `module-name`, and `tailor = "cli.tailor:app"` to `[project.scripts]` (the command lives in the top-level `cli/` package, `cli/tailor.py`);
- add `tailor` to mypy `files`, and `tailor.*` to the strict override;
- new dependencies: `typst` (Python package, compiles in-process) and `pypdf`. No others without asking.

**Tests** go in `tests/tailor/` and reuse `tests/conftest.py` and `tests/fakes.py` (fake LLM provider). No real network or LLM.

**Layout**
```
tailor/
  CLAUDE.md  __init__.py  py.typed  config.py  store.py
  select.py  write.py  validate.py  coverage.py  draft.py
  render/    typst.py  ats_check.py    # §7
  templates/ cv.typ
  data/      tech_terms.txt  verbs.yaml
cli/tailor.py                          # the `tailor` command (§8)
offers/posting.py  offers/posting_url.py  # the posting: DB, file or URL (§6.1)
offers/analysis.py                     # what it asks for, cached (§6.1)
candidate/profile.py                   # load YAML -> schemas.profile, checks, alias index (§5)
candidate/match.py                     # profile skills each requirement asks for (§6.2)
schemas/profile.py  schemas/analysis.py
db/convert.py                          # row_to_offer, moved from finder/store.py
examples/master.example.yaml           # fictional, complete; used by tests and docs
profile/                               # gitignored: the owner's real data
out/                                   # gitignored: drafts and PDFs
```

## 4. Privacy (do this first)

Milestone 1 adds `profile/`, `out/` and `*.pdf` (with an exception for `tests/`) to `.gitignore`, **before** any real profile exists in the tree. Never log CV text, profile text or contact details: log IDs, counts and reasons. The LLM gets only the facts needed for one offer.

## 5. Master profile

`profile/master.yaml` is the only source of truth: a database of facts, not a CV. Pydantic models in `schemas/profile.py` with `extra="forbid"`:

```yaml
person: {name, headline, location, remote, email, phone?, links: [{label, url}],
         work_authorization?, languages: [{name, level}]}
summaries: [{id, text, management?: false, tags}]
skills:    [{id, name, aliases: [], category, level, years?}]
           # category: language|framework|cloud|data|devops|ai|practice|tool
           # level: expert|advanced|working|familiar
experience:
  - {id, company, title, titles_alt: [], start: 2022-03, end: null, folds_into?: role id, location, industry, context,
     facts: [{id, text, skills: [skill ids], metrics: ["40%"], scope: led|owned|built|contributed, tags}]}
projects:  [{id, name, url?, facts: [...]}]
education: [{id, school, degree, start, end}]
certifications: [{id, name, issuer, date}]
```

`tailor profile validate` checks:
- IDs are unique and match `^[a-z0-9-]+$`;
- referenced skill IDs exist;
- dates parse, start ≤ end, no future starts;
- every number in a fact's `text` is in its `metrics`, and vice versa.

It warns about facts with no skills and skills no fact uses. The alias index (`alias → skill id`) is case- and accent-insensitive via `common.text.fold`.

## 6. Pipeline

`offer → analyze → select → write → validate → coverage → draft.yaml (owner edits) → validate → render → ATS check → approve`

### 6.1 Offer and analysis
Input: an offer ID from the `offers` table (`OfferRow` → `db.convert.row_to_offer`) or `--file` with pasted posting text, or `--url` (milestone 7).

The `analyze` call returns `schemas.analysis.OfferAnalysis {title, seniority, language: en|es, domain, requirements: [{id, text, kind: must|nice, skills}], keywords}`.
- Drop any requirement whose `text` isn't in the posting (whitespace- and case-insensitive comparison).
- Cache the analysis in an `offer_analyses` table (in `db/models.py`), keyed by a hash of title + description + a prompt version, so re-tailoring is free.

### 6.2 Selection
Deterministic first: map requirement skills to profile skills through the alias index (`candidate/match.py`), then score facts by musts covered, then nice-to-haves, then recency, then scope. The writer gets the analysis, the top ~40 facts and the summaries, and may only cite IDs it was given.

The 3 most recent roles always appear. Older roles are condensed or dropped to fit the page limit.

### 6.3 Writing (`tailor_write`, one call)
```python
class Line(BaseModel):      text: str; sources: list[str]          # ≥ 1 source
class RoleBlock(BaseModel): experience_id: str; title: str; bullets: list[Line]
class Draft(BaseModel):
    offer_id: str | None; language: Literal["en", "es"]
    headline: Line; summary: list[Line]; skills: list[str]       # skill ids, by relevance
    roles: list[RoleBlock]; projects: list[Line]; education: list[str]; certifications: list[str]
```
Style rules for the prompt:
- every line reworded for this offer, never pasted from the profile; wording changes, content doesn't;
- strong, accurate verbs; the most relevant facts first;
- the offer's terms only through aliases; metrics exactly as written;
- no filler ("passionate", "rockstar"), no first person, past tense for past roles, 1–2 lines per bullet;
- Spanish output: natural Colombian professional Spanish, technology names in English.

### 6.4 Validation (deterministic; runs on LLM output and after every manual edit)
**Errors** (block rendering):
- missing or unknown source IDs;
- a role title that isn't `title` or one of `titles_alt`;
- a number not in the cited facts' `metrics` (normalize "40 %", "forty percent", "2x"/"two times");
- a technology (any profile skill name or alias, plus `data/tech_terms.txt`) that isn't in the profile, or, inside a bullet, isn't among the cited facts' skills;
- a verb stronger than the cited facts' `scope` (tiers in `data/verbs.yaml`);
- a company, school or certification name not in the profile.

**Warnings:**
- `tailor_check` flags lines that may say more than their sources (shown to the owner, never auto-fixed);
- lines copied almost word for word from their facts, or clearly longer than them (padding);
- bullets over ~220 characters;
- the same opening verb repeated;
- more than 2 pages.

If the LLM output has errors, or copied or padded lines, retry once with its answer and the list. Then drop the lines that still have errors and report them. Never invent a source to fix a line.

### 6.5 Coverage report
Each requirement is `covered` (with the line that covers it), `partial` or `gap`, with gaps on musts listed first. It's saved next to the draft, for interview prep now and for the scorer later.

## 7. Rendering

- **Template** (`templates/cv.typ`):
  - single column; no tables, icons, images, skill bars, or content in headers or footers;
  - standard headings in English and Spanish;
  - a sans font that extracts cleanly, 10–11 pt;
  - dates as `Mar 2022 – Present` / `mar. 2022 – actualidad`;
  - contact details as plain text with full URLs.
- **Length:** at most 2 pages. When content overflows, drop projects first, then older roles' bullets, then the lowest-scored bullets. Never go below 10 pt or 1.5 cm margins.
- **Data passing:** the draft goes to Typst as JSON (`sys_inputs` or a JSON file read with `json()`), never interpolated into Typst source, so `#`, `*`, `_`, `$`, `@` in text can't break or inject markup.
- **ATS check** (pypdf read-back) fails the render when the name, email, a section heading or a company is missing from the extracted text, when dates are separated from their role, when the PDF is over 2 pages, or when there are garbled glyphs. It also reports which offer keywords were found and which are missing.
- **Output:** `out/<date>_<company>_<title>/` with `draft.yaml`, `coverage.md` and `cv.pdf`. The file to send is named `<Name>_<Surname>_CV_<Company>.pdf`.

## 8. CLI

```
tailor profile validate | profile stats
tailor make <offer_id> | --file posting.txt  [--lang en|es] [--pages 1|2]
tailor check <draft.yaml>      # re-validate after manual edits
tailor render <draft.yaml>     # validate + render + ATS check
tailor approve <draft.yaml>
tailor list [--status draft|approved]
tailor open <offer_id>
```
After `make`, `draft.yaml` is the source of truth: the owner edits it and runs `render`.

## 9. Milestones

Each one ends with tests passing, ruff and mypy clean, and a CHANGELOG entry under a `# Tailor` heading. Docs (`docs/USER_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, `docs/ARCHITECTURE.md`) are updated in milestones 4 and 5.

1. **Skeleton and profile:**
   - `.gitignore` (§4) and packaging (§3);
   - `TailorSettings`;
   - `schemas/profile.py`, the loader, checks and alias index;
   - `profile validate` and `profile stats`;
   - the example profile (4 roles, 25+ facts, 30+ skills with aliases);
   - the layering test extended to components (`tailor` ↛ `finder`, `finder` ↛ `tailor`).
2. **Rendering first:** Draft model, YAML round-trip, Typst template, ATS check, `render`. The owner can make a base CV by hand at this point.
3. **Validator:** every error and warning in §6.4, as table-driven adversarial tests; `check`.
4. **Generation, the first usable version:**
   - `row_to_offer` moved to `db/convert.py`;
   - offer source (DB ID and `--file`); `schemas/analysis.py`; analysis cached in `offer_analyses`;
   - selection and writing with one retry;
   - coverage report and `make`;
   - one migration: the `offer_analyses` table and the `tailor_*` purposes.
5. **Storage and workflow:** a `tailored_cvs` table in `db/models.py` (offer_id, profile hash, analysis, draft, coverage, pdf path, status, cost) plus its migration; `approve`, `list`, `open`.
6. **Spanish and polish:** Spanish strings and dates, `tailor_check` warnings, page fitting.
7. **Extras:**
   - URL input: the owner chose to move the fetcher and extraction to the shared `web/` package. A URL the finder already stored is read from the database; any other page is fetched through `web.fetch` and read by `web.extract`;
   - an optional cover note of 120–180 words, under the same sourcing and validation rules.

## 10. Testing

- The example profile is the fixture.
- Validator tests must include:
  - an invented metric;
  - "led" over a `contributed` fact;
  - a technology the profile lacks;
  - a valid alias;
  - a number written in words;
  - a fake employer;
  - a Spanish line with an English technology name.
- Render tests compile real PDFs, including text with Typst special characters, and run the ATS check.
- One end-to-end test: fixture offer → fake LLM answers → validated draft → PDF → ATS check passes.
