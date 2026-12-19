# Reverse ATS — CLAUDE.md

A personal job-search system for one user: a senior software engineer in Medellín, Colombia, looking for **remote roles open to Colombia**. Companies screen candidates with software; this system screens offers and prepares applications from the candidate's side.

**Each component has its own `CLAUDE.md` with its rules, scope and milestones. Before working on a component, read its file.** This file only holds what applies to all of them.

## Components and status

| Component | Folder | Status | What it does |
|---|---|---|---|
| Finder | `finder/` | ✅ done | Finds offers (ATS boards, feeds, crawler), checks eligibility for Colombia, stores them |
| Tailor | `tailor/` | 🚧 in progress | Builds a truthful, ATS-friendly CV for one offer, on demand |
| Scorer | `scorer/` | planned | Ranks eligible offers against the candidate's profile |
| Tracker | — | planned | Application state per offer |
| Applier | — | planned, last | Fills application forms, with approval before submitting |

Work only on the component the task is about. Don't change another component's code unless the task needs it; if it does, say so and keep the change minimal.

## Shared stack

- Python **3.15**, **uv**, **ruff**, **mypy** (strict on every package), **pytest** + pytest-asyncio, **respx** for HTTP mocks.
- **PostgreSQL 16** in Docker (`docker compose up -d`, host port **5433**), SQLAlchemy 2.1 async with **asyncpg**, **one Alembic history** in `migrations/` for all components.
- **Pydantic v2** for every schema, **Typer** for CLIs (`finder`, `tailor`, ...; all in the top-level `cli/` package, the only one that imports components), settings via pydantic-settings and env vars (see `.env.example`).
- **LLM**: `/llm/` is the shared provider layer (OpenAI-compatible, DeepSeek by default, strict schemas, per-run budget, every call logged in `llm_calls`). Other components reuse it; don't add another LLM client.
- **HTTP**: `/web/` is the shared web layer: `web/fetch/` is the only way to fetch web pages, and `web/extract/` reads job postings out of them. Its rules (robots.txt, blocklist, rate limits, no anti-bot evasion) apply to every component.
- **Candidate**: `/candidate/` reads the master profile (checks, skill and alias index) and matches an offer's requirements against it.
- **Offers**: `/offers/` reads stored offers (queries, target-role filter), gets a posting from the database, a file or a URL, and analyzes what it asks for, with a cache. Only the finder writes offers.
- **Common**: `/common/` has text helpers (`fold`, numbers, term matching) and logging.

Components import shared packages, never each other; `tests/test_layering.py` enforces it. Code a second component needs moves to a shared package instead of being copied.

Ask before adding a dependency.

## Shared rules

- **Privacy.** The repo is public. Never commit `.env`, `profile/`, `out/`, or any real CV, profile or contact data. Never log CV text, profile text or contact details.
- **Truthfulness.** Nothing the system writes about the candidate may go beyond what the master profile says.
- **The human decides.** Nothing is sent, submitted or applied for without the owner's explicit approval.
- **Tests** never hit the real network or a real LLM. DB tests use `FINDER_TEST_DATABASE_URL`.
- Each milestone ends with tests passing, ruff and mypy clean, and an entry in `CHANGELOG.md` under the component's name.
- Pure functions for parsing and rules, I/O at the edges. Small, focused commits. Leave a `# DECISION:` comment when choosing between reasonable options.

## Docs

- `docs/USER_GUIDE.md`: how to run things.
- `docs/DEVELOPER_GUIDE.md` and `docs/ARCHITECTURE.md`: how the code fits together.
- Update them when a component's behavior or structure changes.
