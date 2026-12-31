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
    from .security_audit import audit_security_settings
except ImportError:
    from auth import auth_bp
    from character_routes import character_api_bp
    from config import BASE_DIR, DEFAULT_DB_PATH
    from db import init_db
    from game_routes import game_api_bp
    from pages import pages_bp
    from security_audit import audit_security_settings


FRONTEND_DIR = BASE_DIR.parent / "Dungeon-walker-frontend"


def create_app() -> Flask:
    security_report = audit_security_settings()
    if not security_report["ok"]:
        issue_codes = ", ".join(issue["code"] for issue in security_report["issues"])
        raise RuntimeError(f"安全配置检查失败 {issue_codes}")

    app = Flask(__name__, template_folder=str(FRONTEND_DIR), static_folder=str(FRONTEND_DIR / "static"))
    app.config["DATABASE"] = os.getenv("DUNGEON_DB_PATH", str(DEFAULT_DB_PATH))
    app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
    app.config.update(
        DEBUG=False,
        ENVIRONMENT=security_report["environment"],
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=security_report["checks"]["session_cookie_secure"],
    )
    app.secret_key = os.getenv("DUNGEON_SECRET_KEY") or secrets.token_hex(32)
    app.json.ensure_ascii = False
    app.register_blueprint(pages_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(character_api_bp)
    app.register_blueprint(game_api_bp)
    init_db(app)
    return app
