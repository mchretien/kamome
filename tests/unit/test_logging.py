from __future__ import annotations

import json
import logging

import pytest

from kamome.logging_setup import REDACTED, configure_logging, get_logger, redact_secrets


def test_redacts_sensitive_keys_recursively() -> None:
    event = {
        "event": "smtp.configured",
        "smtp_password": "hunter2",
        "api_key": "abc",
        "status_code": 200,
        "nested": {"token": "t", "host": "smtp.example.org"},
        "items": [{"secret": "s"}],
    }
    out = redact_secrets(None, "info", event)
    assert out["smtp_password"] == REDACTED
    assert out["api_key"] == REDACTED
    assert out["status_code"] == 200
    assert out["nested"] == {"token": REDACTED, "host": "smtp.example.org"}
    assert out["items"] == [{"secret": REDACTED}]


def test_json_output_never_contains_secret(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")
    get_logger("test").info("login", password="hunter2", user="owner")
    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["password"] == REDACTED
    assert "hunter2" not in line
    logging.getLogger().handlers.clear()
