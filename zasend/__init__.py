from .client import (
    APIError,
    RateLimitError,
    ValidationError,
    ZaSend,
    ZaSendError,
    attachment_from_file,
    verify_webhook_signature,
    verify_webhook_signature_v2,
)

__all__ = [
    "APIError",
    "RateLimitError",
    "ValidationError",
    "ZaSend",
    "ZaSendError",
    "attachment_from_file",
    "verify_webhook_signature",
    "verify_webhook_signature_v2",
]

__version__ = "0.4.0"
