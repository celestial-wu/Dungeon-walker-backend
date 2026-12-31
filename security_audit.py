"""Audit production security settings without displaying secret values."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping


ENVIRONMENTS = {"development", "test", "production"}
DEBUG_VALUES = {"1", "true", "yes", "on"}


def audit_security_settings(environ: Mapping[str, str] | None = None) -> dict:
    source = os.environ if environ is None else environ
    environment = source.get("DUNGEON_ENV", "development").strip().lower()
    secret_key = source.get("DUNGEON_SECRET_KEY", "")
    debug_requested = source.get("FLASK_DEBUG", "").strip().lower() in DEBUG_VALUES
    production = environment == "production"
    secret_is_acceptable = (
        len(secret_key.encode("utf-8")) >= 32
        and len(set(secret_key)) >= 8
        and not any(character.isspace() for character in secret_key)
    )

    issues = []
    if environment not in ENVIRONMENTS:
        issues.append({"code": "INVALID_DUNGEON_ENV"})
    if production and not secret_is_acceptable:
        issues.append({"code": "PRODUCTION_SECRET_REQUIRED"})
    if production and debug_requested:
        issues.append({"code": "PRODUCTION_DEBUG_ENABLED"})

    return {
        "ok": not issues,
        "environment": environment,
        "checks": {
            "production_debug_disabled": not (production and debug_requested),
            "production_secret_configured": not production or secret_is_acceptable,
            "session_cookie_httponly": True,
            "session_cookie_samesite": "Lax",
            "session_cookie_secure": production,
        },
        "issues": issues,
    }


def main() -> int:
    report = audit_security_settings()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
