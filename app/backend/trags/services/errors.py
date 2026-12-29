"""Service errors translated to HTTP responses by the API layer."""

from __future__ import annotations

from typing import Any, Dict, Optional


class ServiceError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "error",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.extra = extra or {}

    def payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"code": self.code, "message": self.message}
        payload.update(self.extra)
        return payload


class NotFoundError(ServiceError):
    def __init__(self, message: str = "Resource not found"):
        super().__init__(message, status_code=404, code="not_found")


class ConflictError(ServiceError):
    def __init__(self, message: str, code: str = "conflict", extra: Optional[Dict[str, Any]] = None):
        super().__init__(message, status_code=409, code=code, extra=extra)


class ForbiddenError(ServiceError):
    def __init__(self, message: str, code: str = "forbidden"):
        super().__init__(message, status_code=403, code=code)


class ValidationError(ServiceError):
    def __init__(self, message: str, code: str = "validation_error", extra: Optional[Dict[str, Any]] = None):
        super().__init__(message, status_code=422, code=code, extra=extra)


_SQLITE_INT_MIN = -(2**63)
_SQLITE_INT_MAX = 2**63 - 1


def is_valid_db_id(value: Any) -> bool:
    """Return True when ``value`` is an integer SQLite can bind as a row id."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX
    )
