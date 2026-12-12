from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler as drf_exception_handler


class DomainError(APIException):
    """Business-rule violation. Plain 400 unless a subclass says otherwise."""

    status_code = 400
    default_detail = "Bad request."
    default_code = "bad_request"


class InvalidTransition(DomainError):
    default_code = "invalid_transition"


class InsufficientBalance(DomainError):
    default_code = "insufficient_balance"


class ActiveSessionExists(DomainError):
    default_code = "active_session_exists"


class Conflict(DomainError):
    status_code = 409
    default_code = "conflict"


def api_exception_handler(exc, context):
    """DRF's default handler, plus a stable machine-readable `code` next to `detail`."""
    response = drf_exception_handler(exc, context)
    if response is not None and isinstance(exc, APIException):
        if isinstance(response.data, dict) and "detail" in response.data:
            codes = exc.get_codes()
            response.data["code"] = codes if isinstance(codes, str) else "error"
    return response
