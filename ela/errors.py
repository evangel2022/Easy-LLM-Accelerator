"""Structured error model shared by runtime, API and backend adapters."""
from __future__ import annotations

from typing import Any


class ElaError(Exception):
    code = "ela_error"
    http_status = 500
    error_type = "server_error"

    def __init__(self, message: str, *, code: str | None = None, http_status: int | None = None,
                 error_type: str | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status
        if error_type is not None:
            self.error_type = error_type
        self.details = details or {}

    def to_openai(self) -> dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": self.error_type,
                "code": self.code,
                "param": self.details.get("param"),
                "details": {k: v for k, v in self.details.items() if k != "param"},
            }
        }


class ConfigError(ElaError):
    code = "invalid_config"
    http_status = 500
    error_type = "server_error"


class InvalidRequestError(ElaError):
    code = "invalid_request_error"
    http_status = 400
    error_type = "invalid_request_error"


class ModelNotFoundError(ElaError):
    code = "model_not_found"
    http_status = 404
    error_type = "invalid_request_error"


class ModelLoadError(ElaError):
    code = "model_load_failed"
    http_status = 500
    error_type = "server_error"


class BackendError(ElaError):
    code = "backend_error"
    http_status = 502
    error_type = "server_error"


class BackendUnavailableError(BackendError):
    code = "backend_unavailable"
    http_status = 503


class InsufficientVRAMError(ElaError):
    code = "insufficient_vram"
    http_status = 503
    error_type = "server_error"


class QueueFullError(ElaError):
    code = "queue_full"
    http_status = 429
    error_type = "rate_limit_error"


class QueueTimeoutError(ElaError):
    code = "queue_timeout"
    http_status = 504
    error_type = "server_error"


class RequestCancelledError(ElaError):
    code = "request_cancelled"
    http_status = 499
    error_type = "cancelled_error"


class RequestTimeoutError(ElaError):
    code = "request_timeout"
    http_status = 504
    error_type = "server_error"


class ContextLengthExceededError(ElaError):
    code = "context_length_exceeded"
    http_status = 400
    error_type = "invalid_request_error"


class UnsupportedParameterError(ElaError):
    code = "unsupported_parameter"
    http_status = 400
    error_type = "invalid_request_error"


class ServiceBusyError(ElaError):
    code = "service_busy"
    http_status = 503
    error_type = "server_error"
