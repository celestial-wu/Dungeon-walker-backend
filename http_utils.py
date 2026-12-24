"""Small HTTP response helpers shared by API blueprints."""

from flask import jsonify


def error_response(code: str, message: str, status: int, fields=None):
    return jsonify({"ok": False, "error": {"code": code, "message": message, "fields": fields or []}}), status
