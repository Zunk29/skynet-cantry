"""Shared input bounds and operator-safe validation diagnostics."""

from pydantic import ValidationError

MAX_TRANSCRIPT_BYTES = 256 * 1024
MAX_REPLIES = 2000


def validation_summary(error: ValidationError) -> str:
    """Describe contract failures without echoing rejected values or extra keys."""
    parts = []
    for item in error.errors(
        include_input=False, include_url=False, include_context=False
    )[:8]:
        kind = item["type"]
        location = item["loc"][:-1] if kind == "extra_forbidden" else item["loc"]
        path = ".".join(str(part) for part in location)[:120] or "payload"
        detail = item["msg"] if kind == "value_error" else kind
        parts.append(f"{path}: {detail[:200]}")
    return "; ".join(parts)[:1000]
