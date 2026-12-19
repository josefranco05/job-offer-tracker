"""What a command prints when the database fails (cli/errors.py)."""

from __future__ import annotations

import pytest
import typer
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from cli.errors import EXIT_FAILURE, run_db


class _DriverError(Exception):
    def __init__(self, message: str, sqlstate: str | None = None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


async def _raise(exc: Exception) -> None:
    raise exc


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (OperationalError(None, None, OSError("refused")), "Database unavailable (refused)"),
        (OperationalError(None, None, TimeoutError()), "Database unavailable (TimeoutError)"),
        (ProgrammingError(None, None, _DriverError("x", "42P01")), "alembic upgrade head"),
    ],
)
def test_known_failures_read_the_same_everywhere(
    exc: Exception, expected: str, private: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit) as caught:
        run_db(_raise(exc), private=private)
    assert caught.value.exit_code == EXIT_FAILURE
    assert expected in capsys.readouterr().err


def test_private_errors_never_show_values(capsys: pytest.CaptureFixture[str]) -> None:
    bug = IntegrityError("INSERT ...", {"draft": "secret CV text"}, _DriverError("secret CV text"))
    with pytest.raises(typer.Exit):
        run_db(_raise(bug), private=True)
    err = capsys.readouterr().err
    assert "_DriverError" in err and "secret" not in err
    with pytest.raises(IntegrityError):  # the finder keeps the traceback
        run_db(_raise(bug))
