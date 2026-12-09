"""Append-only JSONL audit log (who asked what, which sources were released)."""
import json
import os
from datetime import datetime, timezone

import config


def log(event: str, user=None, **fields) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": event,
        "user": getattr(user, "username", None),
        "role": getattr(user, "role", None),
        "team": getattr(user, "team", None),
    }
    for key, value in fields.items():
        record[key] = value[:500] if isinstance(value, str) else value
    config.AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(config.AUDIT_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def tail(n: int = 20) -> list[str]:
    if not config.AUDIT_LOG.exists():
        return []
    with open(config.AUDIT_LOG, encoding="utf-8") as fh:
        return fh.read().splitlines()[-n:]
