"""COOLEMS CLIENT entry helpers.

The desktop shell (desktop.py) has no CLI port parser, no port manager and no UI TLS
config - only the sensitive-data redaction used by the logging handlers remains.
"""

from .sensitive_filter import (
    redact_sensitive_data,
    redact_email,
    SensitiveLogFilter,
)

__all__ = [
    "redact_sensitive_data",
    "redact_email",
    "SensitiveLogFilter",
]
