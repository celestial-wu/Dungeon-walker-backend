"""Read-only system notices for the character's current location."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

try:
    from .game_catalog import BOARD_NOTICES, TRAVEL_LOCATIONS
    from .game_errors import GameActionError
except ImportError:
    from game_catalog import BOARD_NOTICES, TRAVEL_LOCATIONS
    from game_errors import GameActionError


def _valid_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) is not None


def _timestamp(value) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value, re.ASCII):
        raise ValueError
    return datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)


def _visible(notice_id, notice, location_id, now):
    # A missing or misspelled scope must never turn a local notice into a global one.
    if (not _valid_id(notice_id) or not isinstance(notice, dict)
            or set(notice) != {"title", "body", "location_id", "published_at", "expires_at"}):
        raise ValueError
    for key, maximum in (("title", 128), ("body", 4000)):
        text = notice[key]
        if not isinstance(text, str) or not text.strip() or len(text) > maximum:
            raise ValueError
    scope = notice["location_id"]
    if scope is not None and (not isinstance(scope, str) or scope not in TRAVEL_LOCATIONS):
        raise ValueError
    start = _timestamp(notice["published_at"])
    end = _timestamp(notice["expires_at"]) if notice["expires_at"] is not None else None
    if end is not None and end <= start:
        raise ValueError
    return scope in (None, location_id) and start <= now and (end is None or now < end)


def board_page(location_id: str, before: str | None, limit: int, *, now: datetime | None = None) -> dict:
    """Filter before pagination so hidden notices cannot be used as cursor anchors."""
    if before is not None and not _valid_id(before):
        raise GameActionError("VALIDATION_FAILED", "公告游标无效", 422)
    if not isinstance(BOARD_NOTICES, dict):
        raise GameActionError("INTERNAL_ERROR", "公告目录配置异常", 500)
    now = now or datetime.now(timezone.utc)
    visible = []
    for notice_id, notice in BOARD_NOTICES.items():
        try:
            if _visible(notice_id, notice, location_id, now):
                visible.append({"notice_id": notice_id, **notice})
        except ValueError:
            logging.getLogger(__name__).error("Invalid board notice: %r", notice_id)

    visible.sort(key=lambda item: (item["published_at"], item["notice_id"]), reverse=True)
    start = 0
    if before is not None:
        for index, item in enumerate(visible):
            if item["notice_id"] == before:
                start = index + 1
                break
        else:
            raise GameActionError("VALIDATION_FAILED", "公告游标已失效，请重新读取首页", 422)
    page = visible[start:start + limit]
    return {
        "notices": page,
        "next_cursor": page[-1]["notice_id"] if start + limit < len(visible) else None,
    }
