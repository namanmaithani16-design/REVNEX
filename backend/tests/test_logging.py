"""Structured logging output and redaction."""

import json
import logging

from app.core.logging import JsonFormatter, request_id_ctx


def _record(**extra: object) -> logging.LogRecord:
    record = logging.makeLogRecord({"name": "revnex.test", "levelname": "INFO", "msg": "hello"})
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_emits_one_json_object_with_extras() -> None:
    token = request_id_ctx.set("req-1")
    try:
        line = JsonFormatter().format(_record(path="/api/v1/health", status_code=200))
    finally:
        request_id_ctx.reset(token)

    payload = json.loads(line)
    assert payload["message"] == "hello"
    assert payload["level"] == "INFO"
    assert payload["request_id"] == "req-1"
    assert payload["path"] == "/api/v1/health"
    assert payload["status_code"] == 200


def test_sensitive_extra_fields_are_redacted() -> None:
    payload = json.loads(
        JsonFormatter().format(_record(password="hunter2", api_token="abc", user_count=3))
    )
    assert payload["password"] == "[REDACTED]"
    assert payload["api_token"] == "[REDACTED]"
    assert payload["user_count"] == 3
