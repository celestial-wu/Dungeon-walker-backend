"""HTML page routes for login, character slots, character creation, and adventure."""

from __future__ import annotations

from contextlib import closing

from flask import Blueprint, current_app, redirect, render_template, url_for

try:
    from .auth import current_user, login_required
    from .config import ABILITY_NAMES, CATALOG, MAX_CHARACTERS_PER_USER
    from .csrf import csrf_token
    from .db import connect_db
    from .serializers import character_card, serialize_character, serialize_user
except ImportError:
    from auth import current_user, login_required
    from config import ABILITY_NAMES, CATALOG, MAX_CHARACTERS_PER_USER
    from csrf import csrf_token
    from db import connect_db
    from serializers import character_card, serialize_character, serialize_user


pages_bp = Blueprint("pages", __name__)


@pages_bp.get("/")
def home_page():
    if current_user():
        return redirect(url_for("pages.characters_page"))
    return redirect(url_for("pages.login_page"))


@pages_bp.get("/login")
def login_page():
    if current_user():
        return redirect(url_for("pages.characters_page"))
    return render_template("login.html")


@pages_bp.get("/characters")
@login_required
def characters_page():
    user = current_user()
    with closing(connect_db(current_app)) as connection:
        rows = connection.execute("SELECT * FROM characters WHERE owner_id = ? ORDER BY created_at", (user["id"],)).fetchall()
    characters = [character_card(serialize_character(row)) for row in rows]
    return render_template("characters.html", user=serialize_user(user), characters=characters, max_characters=MAX_CHARACTERS_PER_USER, catalog=CATALOG)


@pages_bp.get("/characters/new")
@login_required
def new_character_page():
    user = serialize_user(current_user())
    with closing(connect_db(current_app)) as connection:
        rows = connection.execute("SELECT id FROM characters WHERE owner_id = ?", (user["id"],))
        user["character_ids"] = [row["id"] for row in rows]
    return render_template("index.html", catalog=CATALOG, user=user)


@pages_bp.get("/game/<character_id>")
@login_required
def game_page(character_id: str):
    user = current_user()
    with closing(connect_db(current_app)) as connection:
        row = connection.execute(
            "SELECT * FROM characters WHERE id = ? AND owner_id = ?",
            (character_id, user["id"]),
        ).fetchone()
    if not row:
        return redirect(url_for("pages.characters_page"))
    character = character_card(serialize_character(row))
    return render_template(
        "game.html", user=serialize_user(user), character=character,
        catalog=CATALOG, ability_names=ABILITY_NAMES, csrf_token=csrf_token(),
    )
