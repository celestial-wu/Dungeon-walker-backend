"""Application construction and blueprint registration."""

from __future__ import annotations

import os
import secrets

from flask import Flask

try:
    from .auth import auth_bp
    from .character_routes import character_api_bp
    from .config import BASE_DIR, DEFAULT_DB_PATH
    from .db import init_db
    from .game_routes import game_api_bp
    from .pages import pages_bp
except ImportError:
    from auth import auth_bp
    from character_routes import character_api_bp
    from config import BASE_DIR, DEFAULT_DB_PATH
    from db import init_db
    from game_routes import game_api_bp
    from pages import pages_bp


FRONTEND_DIR = BASE_DIR.parent / "Dungeon-walker-frontend"


def create_app() -> Flask:
    app = Flask(__name__, template_folder=str(FRONTEND_DIR), static_folder=str(FRONTEND_DIR / "static"))
    app.config["DATABASE"] = os.getenv("DUNGEON_DB_PATH", str(DEFAULT_DB_PATH))
    app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
    app.secret_key = os.getenv("DUNGEON_SECRET_KEY", secrets.token_hex(32))
    app.json.ensure_ascii = False
    app.register_blueprint(pages_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(character_api_bp)
    app.register_blueprint(game_api_bp)
    init_db(app)
    return app
