from __future__ import annotations

import json
import logging

from common.log import JsonFormatter


def test_json_formatter_includes_extra_fields() -> None:
    record = logging.LogRecord("finder.crawl", logging.INFO, __file__, 1, "skip %s", ("x",), None)
    record.reason = "robots_disallow"
    record.url = "https://example.com/private"
    out = json.loads(JsonFormatter().format(record))
    assert out["msg"] == "skip x"
    assert out["level"] == "INFO"
    assert out["logger"] == "finder.crawl"
    assert out["reason"] == "robots_disallow"
    assert out["url"] == "https://example.com/private"
    assert "args" not in out
    assert out["ts"].endswith("+00:00")
