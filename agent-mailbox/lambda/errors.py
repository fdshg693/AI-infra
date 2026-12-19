"""Errors that become HTTP responses."""

from __future__ import annotations


class ApiError(Exception):
    """A refusal. ``message`` is shown to the caller, so it never quotes a token."""

    def __init__(self, status: int, code: str, message: str, **extra: object) -> None:
        super().__init__(message)
        self.status = status
        self.payload = {"error": {"code": code, "message": message}, **extra}


def invalid(message: str) -> ApiError:
    return ApiError(400, "invalid", message)


def busy() -> ApiError:
    return ApiError(503, "busy", "too many simultaneous changes; try again")
