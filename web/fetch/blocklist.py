"""Owner-editable domain blocklist (``config/blocklist.txt``, finder/CLAUDE.md §3)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit


class Blocklist:
    def __init__(self, domains: Iterable[str] = ()) -> None:
        self._domains = frozenset(d.strip().lower().lstrip(".") for d in domains if d.strip())

    @classmethod
    def load(cls, path: Path) -> Blocklist:
        if not path.exists():
            return cls()
        lines = path.read_text(encoding="utf-8").splitlines()
        return cls(line.split("#", 1)[0] for line in lines)

    def is_blocked(self, url_or_host: str) -> bool:
        """True if the host or any parent domain is listed (``uk.linkedin.com`` → blocked)."""
        target = url_or_host if "://" in url_or_host else f"//{url_or_host}"
        host = (urlsplit(target).hostname or "").rstrip(".")
        parts = host.split(".")
        return any(".".join(parts[i:]) in self._domains for i in range(len(parts)))
