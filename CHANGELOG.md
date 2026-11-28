# Changelog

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
  constraints are enforced. They skip when Postgres isn't reachable.
