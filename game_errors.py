"""Shared action errors and validation for client intent fields."""

from __future__ import annotations


class GameActionError(Exception):
    def __init__(self, code: str, message: str, status: int, fields=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.fields = fields or []


def validate_intent(payload: dict, *id_fields: str, quantity: bool = False) -> None:
    allowed = set(id_fields)
    fields = []
    if quantity:
        allowed.add("quantity")
        count = payload.get("quantity")
        if type(count) is not int or not 1 <= count <= 2**63 - 1:
            fields.append({"field": "payload.quantity", "message": "必须是可保存的正整数"})
    for name in id_fields:
        value = payload.get(name)
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            fields.append({"field": f"payload.{name}", "message": "必须是 1 到 128 字符的 ID"})
    for name in sorted(set(payload) - allowed):
        fields.append({"field": f"payload.{name}", "message": "字段不允许由客户端提交"})
    if fields:
        raise GameActionError("VALIDATION_FAILED", "动作参数无效", 422, fields)
