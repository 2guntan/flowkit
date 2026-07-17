"""Authentication and filesystem guards for local trust seams."""

import os
import secrets
from pathlib import Path

from fastapi import Header, HTTPException

from agent.config import OUTPUT_DIR


WARABA_KEY_HEADER = "X-Waraba-Key"


def require_waraba_key(
    supplied_key: str | None = Header(default=None, alias=WARABA_KEY_HEADER),
) -> None:
    """Fail closed unless the caller presents the configured local key."""
    expected_key = os.environ.get("WARABA_LOCAL_API_KEY", "")
    if not expected_key:
        raise HTTPException(503, "Waraba local API key is not configured")
    if supplied_key is None:
        raise HTTPException(401, "Missing Waraba local API key")
    if not secrets.compare_digest(supplied_key, expected_key):
        raise HTTPException(403, "Invalid Waraba local API key")


def validate_upload_path(raw_path: str) -> Path:
    """Resolve an upload source and require it to remain inside an allowed root."""
    configured = os.environ.get("FLOWKIT_UPLOAD_ROOTS", str(OUTPUT_DIR))
    roots = [
        Path(value).expanduser().resolve()
        for value in configured.split(os.pathsep)
        if value.strip()
    ]
    if not roots:
        raise HTTPException(503, "No upload roots are configured")
    try:
        candidate = Path(raw_path).expanduser().resolve(strict=True)
    except FileNotFoundError as error:
        raise HTTPException(404, "Upload file not found") from error
    if not candidate.is_file():
        raise HTTPException(400, "Upload path must be a regular file")
    if not any(candidate.is_relative_to(root) for root in roots):
        raise HTTPException(403, "Upload path is outside configured roots")
    return candidate
