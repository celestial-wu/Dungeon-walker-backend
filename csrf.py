"""Session-backed CSRF token helpers for browser game actions."""

from __future__ import annotations

import secrets

from flask import request, session


SESSION_KEY = "_csrf_token"
HEADER_NAME = "X-CSRF-Token"


def csrf_token() -> str:
    token = session.get(SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[SESSION_KEY] = token
    return token


def csrf_is_valid() -> bool:
    expected = session.get(SESSION_KEY)
    provided = request.headers.get(HEADER_NAME, "")
    return bool(expected and provided and secrets.compare_digest(expected, provided))
