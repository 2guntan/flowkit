"""Normalize and resolve one submitted Flow video without resubmission."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class VideoSubmissionContractError(ValueError):
    """Flow returned a video submission shape that cannot be resumed safely."""


@dataclass(frozen=True)
class VideoSubmission:
    schema: str
    operations: tuple[dict[str, Any], ...]
    decision_id: str


@dataclass(frozen=True)
class ResolvedVideo:
    media_id: str
    provider_url: str | None = None
    local_path: Path | None = None


def _agent_dir() -> Path:
    return Path(
        os.environ.get("FLOW_AGENT_DIR", Path.home() / ".flow-agent")
    ).expanduser()


def video_content_path(decision_id: str) -> Path:
    return _agent_dir() / "waraba-video-content" / f"{decision_id}.mp4"


def video_submission_path(decision_id: str) -> Path:
    return _agent_dir() / "waraba-video-submissions" / f"{decision_id}.json"


def normalize_video_operations(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize Flow's legacy and workflow submission schemas."""
    data = result.get("data", result)
    if not isinstance(data, dict):
        return []
    operations = data.get("operations")
    if isinstance(operations, list) and operations:
        return operations
    workflows = data.get("workflows")
    if not isinstance(workflows, list):
        return []
    normalized = []
    for workflow in workflows:
        workflow_name = str(workflow.get("name", ""))
        media_id = str(workflow.get("metadata", {}).get("primaryMediaId", ""))
        if workflow_name and media_id:
            normalized.append({
                "status": "MEDIA_GENERATION_STATUS_PENDING",
                "operation": {
                    "name": workflow_name,
                    "metadata": {"video": {"mediaId": media_id}},
                },
                "_workflow_mode": True,
                "_primary_media_id": media_id,
            })
    return normalized


def capture_video_submission(
    result: dict[str, Any],
    *,
    decision_id: str,
    pilot_id: str,
) -> VideoSubmission:
    """Persist a sanitized receipt, then normalize legacy or workflow schemas."""
    data = result.get("data", result)
    if not isinstance(data, dict):
        data = {}
    operations = data.get("operations")
    workflows = data.get("workflows")
    schema = "unknown"
    normalized = normalize_video_operations(result)
    identifiers: list[dict[str, str]] = []

    if isinstance(operations, list) and len(operations) == 1:
        schema = "operations"
        operation_name = operations[0].get("operation", {}).get("name", "")
        identifiers.append({"operation_name": str(operation_name)})
    elif isinstance(workflows, list) and len(workflows) == 1:
        workflow = workflows[0]
        workflow_name = str(workflow.get("name", ""))
        media_id = str(
            workflow.get("metadata", {}).get("primaryMediaId", "")
        )
        if workflow_name and media_id:
            schema = "workflows"
            identifiers.append({
                "workflow_name": workflow_name,
                "primary_media_id": media_id,
            })

    receipt = {
        "schema_version": "0.1.0",
        "decision_id": decision_id,
        "pilot_id": pilot_id,
        "captured_at_unix": int(time.time()),
        "schema": schema,
        "top_level_keys": sorted(str(key) for key in result),
        "data_keys": sorted(str(key) for key in data),
        "operation_count": len(operations) if isinstance(operations, list) else 0,
        "workflow_count": len(workflows) if isinstance(workflows, list) else 0,
        "identifiers": identifiers,
        "raw_provider_payload_persisted": False,
    }
    receipt_dir = _agent_dir() / "waraba-video-submissions"
    receipt_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    receipt_path = video_submission_path(decision_id)
    try:
        descriptor = os.open(
            receipt_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
    except FileExistsError as error:
        raise VideoSubmissionContractError(
            "video submission receipt already exists"
        ) from error
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(receipt, handle, indent=2, sort_keys=True)
        handle.write("\n")

    if len(normalized) != 1:
        raise VideoSubmissionContractError(
            "Flow returned an unsupported video submission schema"
        )
    return VideoSubmission(schema, tuple(normalized), decision_id)


def load_video_submission(
    *,
    decision_id: str,
    pilot_id: str,
) -> VideoSubmission:
    """Rebuild a resumable submission solely from its sanitized local receipt."""
    path = video_submission_path(decision_id)
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise VideoSubmissionContractError(
            "video submission receipt not found"
        ) from error
    except (OSError, json.JSONDecodeError) as error:
        raise VideoSubmissionContractError(
            "video submission receipt is unreadable"
        ) from error
    if (
        receipt.get("decision_id") != decision_id
        or receipt.get("pilot_id") != pilot_id
    ):
        raise VideoSubmissionContractError(
            "video submission receipt does not match the recovery request"
        )
    schema = receipt.get("schema")
    identifiers = receipt.get("identifiers")
    if not isinstance(identifiers, list) or len(identifiers) != 1:
        raise VideoSubmissionContractError(
            "video submission receipt has an invalid identifier count"
        )
    identifier = identifiers[0]
    if schema == "workflows":
        workflow_name = str(identifier.get("workflow_name", ""))
        media_id = str(identifier.get("primary_media_id", ""))
        if workflow_name and media_id:
            operation = {
                "status": "MEDIA_GENERATION_STATUS_PENDING",
                "operation": {
                    "name": workflow_name,
                    "metadata": {"video": {"mediaId": media_id}},
                },
                "_workflow_mode": True,
                "_primary_media_id": media_id,
            }
            return VideoSubmission(schema, (operation,), decision_id)
    if schema == "operations":
        operation_name = str(identifier.get("operation_name", ""))
        if operation_name:
            operation = {
                "status": "MEDIA_GENERATION_STATUS_PENDING",
                "operation": {"name": operation_name},
            }
            return VideoSubmission(schema, (operation,), decision_id)
    raise VideoSubmissionContractError(
        "video submission receipt cannot be recovered"
    )


def _resolved_legacy(operation: dict[str, Any]) -> ResolvedVideo | None:
    if operation.get("status") != "MEDIA_GENERATION_STATUS_SUCCESSFUL":
        return None
    video = operation.get("operation", {}).get("metadata", {}).get("video", {})
    media_id = str(video.get("mediaId", ""))
    provider_url = str(video.get("fifeUrl", ""))
    if media_id and provider_url:
        return ResolvedVideo(media_id=media_id, provider_url=provider_url)
    raise VideoSubmissionContractError(
        "successful Flow operation omitted video identity or URL"
    )


async def resolve_video_submission(
    client: Any,
    submission: VideoSubmission,
    *,
    timeout_seconds: int,
    poll_interval_seconds: int,
) -> ResolvedVideo:
    """Resolve the same submitted operation; this function never generates."""
    if submission.schema == "workflows":
        media_id = str(submission.operations[0].get("_primary_media_id", ""))
        target = video_content_path(submission.decision_id)
        if target.is_file():
            content = target.read_bytes()
            if len(content) < 12 or content[4:8] != b"ftyp":
                raise VideoSubmissionContractError(
                    "locally resolved workflow content is not MP4"
                )
            return ResolvedVideo(media_id=media_id, local_path=target)
        deadline = time.monotonic() + timeout_seconds
        while True:
            result = await client.get_media(media_id)
            data = result.get("data", result)
            video = data.get("video", {}) if isinstance(data, dict) else {}
            encoded = video.get("encodedVideo", "") if isinstance(video, dict) else ""
            if encoded:
                try:
                    content = base64.b64decode(encoded, validate=True)
                except (ValueError, binascii.Error) as error:
                    raise VideoSubmissionContractError(
                        "Flow returned invalid encoded video content"
                    ) from error
                if len(content) < 12 or content[4:8] != b"ftyp":
                    raise VideoSubmissionContractError(
                        "Flow returned non-MP4 workflow content"
                    )
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    descriptor = os.open(
                        target,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600,
                    )
                except FileExistsError as error:
                    raise VideoSubmissionContractError(
                        "resolved video content already exists"
                    ) from error
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(content)
                return ResolvedVideo(media_id=media_id, local_path=target)
            if time.monotonic() >= deadline:
                raise TimeoutError("Flow workflow video timed out")
            await asyncio.sleep(poll_interval_seconds)

    current = list(submission.operations)
    deadline = time.monotonic() + timeout_seconds
    while True:
        resolved = _resolved_legacy(current[0])
        if resolved:
            return resolved
        if current[0].get("status") == "MEDIA_GENERATION_STATUS_FAILED":
            raise VideoSubmissionContractError("Flow video operation failed")
        if time.monotonic() >= deadline:
            raise TimeoutError("Flow video operation timed out")
        result = await client.check_video_status(current)
        data = result.get("data", result)
        current = data.get("operations", []) if isinstance(data, dict) else []
        if not isinstance(current, list) or len(current) != 1:
            raise VideoSubmissionContractError(
                "Flow returned an invalid video status operation count"
            )
        resolved = _resolved_legacy(current[0])
        if resolved:
            return resolved
        await asyncio.sleep(poll_interval_seconds)
