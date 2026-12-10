from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from finder.seeds import SeedError, add_seed, load_seeds, parse_target

HEADER = "# Companies to watch.\n# Second comment line.\n"


def test_load_mixed_board_formats(tmp_path: Path) -> None:
    path = tmp_path / "seeds.yaml"
    path.write_text(
        HEADER + "ats:\n"
        "  greenhouse:\n"
        "    - acme\n"
        "    - slug: globex\n"
        "      company: Globex Corp\n"
        "      domain: https://www.globex.com\n"
        "  lever: [initech]\n"
        "  ashby:\n"
        "domains:\n"
        "  - Example.COM\n",
        encoding="utf-8",
    )
    seeds = load_seeds(path)
    boards = [(ats, b.slug, b.company, b.domain) for ats, b in seeds.boards()]
    assert boards == [
        ("greenhouse", "acme", None, None),
        ("greenhouse", "globex", "Globex Corp", "globex.com"),
        ("lever", "initech", None, None),
    ]
    assert seeds.domains == ["example.com"]
    assert seeds.find_board("greenhouse", "GLOBEX") is not None


def test_missing_file_is_empty(tmp_path: Path) -> None:
    assert load_seeds(tmp_path / "nope.yaml").boards() == []


@pytest.mark.parametrize(
    "content",
    [
        "ats:\n  workday: [acme]\n",  # unsupported ATS
        "ats:\n  lever: ['bad slug!']\n",
        "domains: ['not a domain']\n",
        "unknown_key: 1\n",
    ],
)
def test_invalid_seeds_rejected(tmp_path: Path, content: str) -> None:
    path = tmp_path / "seeds.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises((ValidationError, SeedError)):
        load_seeds(path)


def test_add_seed_round_trip_keeps_header(tmp_path: Path) -> None:
    path = tmp_path / "seeds.yaml"
    path.write_text(HEADER + "ats: {}\ndomains: []\n", encoding="utf-8")
    assert add_seed(path, "greenhouse:acme") == ("greenhouse:acme", True)
    assert add_seed(path, "lever:globex") == ("lever:globex", True)
    assert add_seed(path, "https://www.Example.com/careers") == ("example.com", True)
    assert add_seed(path, "greenhouse:ACME") == ("greenhouse:ACME", False)  # already there
    assert add_seed(path, "example.com") == ("example.com", False)

    text = path.read_text(encoding="utf-8")
    assert text.startswith(HEADER)
    seeds = load_seeds(path)
    assert [(a, b.slug) for a, b in seeds.boards()] == [("greenhouse", "acme"), ("lever", "globex")]
    assert seeds.domains == ["example.com"]


def test_add_seed_preserves_rich_entries(tmp_path: Path) -> None:
    path = tmp_path / "seeds.yaml"
    path.write_text(
        "ats:\n  lever:\n    - slug: globex\n      company: Globex Corp\n", encoding="utf-8"
    )
    add_seed(path, "lever:initech")
    board = load_seeds(path).find_board("lever", "globex")
    assert board is not None and board.company == "Globex Corp"


@pytest.mark.parametrize("target", ["workday:acme", "lever:", "lever:bad slug", "nodots", ""])
def test_parse_target_rejects_bad_input(target: str) -> None:
    with pytest.raises(SeedError):
        parse_target(target)
