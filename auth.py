"""Session authentication helpers and account API endpoints."""

from __future__ import annotations

import re
import sqlite3
import uuid
from contextlib import closing
from functools import wraps

from flask import Blueprint, current_app, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from .db import connect_db, utc_now
    from .csrf import csrf_token
    from .http_utils import error_response
    from .serializers import serialize_character, serialize_user
except ImportError:
    from db import connect_db, utc_now
    from csrf import csrf_token
    from http_utils import error_response
    from serializers import serialize_character, serialize_user


auth_bp = Blueprint("auth", __name__)


def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    with closing(connect_db(current_app)) as connection:
        return connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            if request.path.startswith("/api/"):
                return error_response("AUTH_REQUIRED", "请先登录", 401)
            return redirect(url_for("pages.login_page", next=request.path))
        return view(*args, **kwargs)

    return wrapped


@auth_bp.post("/api/v1/auth/register")
def register():
    if not request.is_json:
        return error_response("INVALID_CONTENT_TYPE", "请求必须使用 application/json", 415)
    payload = request.get_json(silent=True) or {}
    username = payload.get("username", "")
    password = payload.get("password", "")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff]{3,24}", username.strip()):
        return error_response("INVALID_USERNAME", "账号需为 3 到 24 位字母、数字、下划线或中文", 422)
    if not isinstance(password, str) or len(password) < 6 or len(password) > 128:
        return error_response("INVALID_PASSWORD", "密码需为 6 到 128 位", 422)
    username = username.strip()
    user_id = str(uuid.uuid4())
    try:
        with closing(connect_db(current_app)) as connection:
            connection.execute(
                "INSERT INTO users (id, username, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (user_id, username, generate_password_hash(password), utc_now()),
            )
            user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            connection.commit()
    except sqlite3.IntegrityError:
        return error_response("USERNAME_EXISTS", "这个账号已经注册", 409)
    session.clear()
    session["user_id"] = user_id
    csrf_token()
    return jsonify({"user": serialize_user(user)}), 201


@auth_bp.post("/api/v1/auth/login")
def login():
    if not request.is_json:
        return error_response("INVALID_CONTENT_TYPE", "请求必须使用 application/json", 415)
    payload = request.get_json(silent=True) or {}
    username = payload.get("username", "")
    password = payload.get("password", "")
    if not isinstance(username, str) or not isinstance(password, str):
        return error_response("INVALID_CREDENTIALS", "账号或密码错误", 401)
    with closing(connect_db(current_app)) as connection:
        user = connection.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
    if not user or not check_password_hash(user["password_hash"], password):
        return error_response("INVALID_CREDENTIALS", "账号或密码错误", 401)
    session.clear()
    session["user_id"] = user["id"]
    csrf_token()
    return jsonify({"user": serialize_user(user)})


@auth_bp.post("/api/v1/auth/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@auth_bp.get("/api/v1/me")
@login_required
def me():
    user = current_user()
    with closing(connect_db(current_app)) as connection:
        rows = connection.execute("SELECT * FROM characters WHERE owner_id = ? ORDER BY created_at", (user["id"],)).fetchall()
    return jsonify({"user": serialize_user(user), "characters": [serialize_character(row) for row in rows]})
