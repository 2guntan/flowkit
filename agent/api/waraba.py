"""Stable, authenticated interface exposed to the Waraba runtime."""

import base64
import mimetypes
import os
import re
import time
from pathlib import Path
from uuid import UUID

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from agent.config import (
    FLOWKIT_VERSION,
    IMAGE_MODELS,
    API_HOST,
    API_PORT,
    MAX_CONCURRENT_REQUESTS,
    VIDEO_POLL_INTERVAL,
    VIDEO_POLL_TIMEOUT,
    VIDEO_MODELS,
    WARABA_CONTRACT_VERSION,
)
from agent.security import require_waraba_key, validate_upload_path
from agent.services.flow_client import get_flow_client
from agent.services.video_submission import (
    VideoSubmissionContractError,
    capture_video_submission,
    load_video_submission,
    resolve_video_submission,
    video_content_path,
)
from agent.worker._parsing import _extract_media_id, _extract_output_url, _is_error


router = APIRouter(
    prefix="/waraba/v1",
    tags=["waraba"],
    dependencies=[Depends(require_waraba_key)],
)


IMAGE_ASPECT_RATIOS = {
    "16:9": "IMAGE_ASPECT_RATIO_LANDSCAPE",
    "4:3": "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE",
    "1:1": "IMAGE_ASPECT_RATIO_SQUARE",
    "3:4": "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR",
    "9:16": "IMAGE_ASPECT_RATIO_PORTRAIT",
}


class WarabaImageGenerationRequest(BaseModel):
    trial_id: str = Field(pattern=r"^TRI-[A-Z0-9][A-Z0-9_-]{2,63}$")
    project_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=20_000)
    aspect_ratio: Literal["16:9", "4:3", "1:1", "3:4", "9:16"]
    output_count: Literal[1] = 1
    paygate_tier: Literal["PAYGATE_TIER_ONE", "PAYGATE_TIER_TWO"] = (
        "PAYGATE_TIER_ONE"
    )
    reference_media_ids: list[str] = Field(default_factory=list, max_length=1)


class WarabaReferenceUploadRequest(BaseModel):
    project_id: str = Field(min_length=1)
    file_path: str = Field(min_length=1)


class WarabaVideoAuthorization(BaseModel):
    decision_id: str = Field(pattern=r"^DEC-[A-Z0-9][A-Z0-9_-]{2,127}$")
    decision: Literal["AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY"]
    expected_credits_before: int = Field(ge=20)
    max_cost_credits: Literal[20]
    authorized_model: Literal["veo_3_1_i2v_s_fast"]
    no_retry: Literal[True]
    upscale: Literal[False]


class WarabaVideoGenerationRequest(BaseModel):
    pilot_id: str = Field(pattern=r"^VID-[A-Z0-9][A-Z0-9_-]{2,63}$")
    project_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=2_000)
    start_image_media_id: str = Field(min_length=1)
    aspect_ratio: Literal["16:9"]
    duration_seconds: Literal[8]
    output_count: Literal[1]
    paygate_tier: Literal["PAYGATE_TIER_ONE"]
    authorization: WarabaVideoAuthorization


class WarabaVideoRecoveryRequest(BaseModel):
    pilot_id: str = Field(pattern=r"^VID-[A-Z0-9][A-Z0-9_-]{2,63}$")
    authorization: WarabaVideoAuthorization


def _video_authorization_marker(decision_id: str) -> Path:
    agent_dir = Path(
        os.environ.get("FLOW_AGENT_DIR", Path.home() / ".flow-agent")
    ).expanduser()
    return agent_dir / "waraba-video-authorizations" / f"{decision_id}.used"


def _consume_video_authorization(decision_id: str, pilot_id: str) -> None:
    """Persistently consume a decision before provider submission.

    A failed submission remains consumed by design: this endpoint implements the
    approved no-retry contract and must never turn a client retry into new spend.
    """
    marker = _video_authorization_marker(decision_id)
    ledger_dir = marker.parent
    ledger_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise HTTPException(
            409, "video authorization was already consumed"
        ) from error
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(f"pilot_id={pilot_id}\nconsumed_at={int(time.time())}\n")


def _assert_consumed_video_authorization(decision_id: str, pilot_id: str) -> None:
    marker = _video_authorization_marker(decision_id)
    try:
        marker_text = marker.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise HTTPException(
            409, "video authorization was not consumed; recovery is forbidden"
        ) from error
    if f"pilot_id={pilot_id}\n" not in marker_text:
        raise HTTPException(409, "video authorization belongs to another pilot")


def _video_result_payload(
    *,
    pilot_id: str,
    authorization: WarabaVideoAuthorization,
    model: str,
    media_id: str,
    download_url: str,
    credits_after: int,
) -> dict:
    actual_cost = authorization.expected_credits_before - credits_after
    if actual_cost < 0:
        raise HTTPException(502, "Flow returned an invalid post-generation credit balance")
    if actual_cost > authorization.max_cost_credits:
        raise HTTPException(502, "video generation exceeded the authorized credit ceiling")
    return {
        "contract_version": WARABA_CONTRACT_VERSION,
        "pilot_id": pilot_id,
        "provider": "google-flow-via-flowkit",
        "model": model,
        "requested_aspect_ratio": "16:9",
        "provider_aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "duration_seconds": 8,
        "output_count": 1,
        "media_id": str(media_id),
        "download_url": download_url,
        "credits_before": authorization.expected_credits_before,
        "credits_after": credits_after,
        "actual_cost_credits": actual_cost,
        "max_cost_credits": authorization.max_cost_credits,
        "authorization_id": authorization.decision_id,
    }


@router.get("/capabilities")
async def capabilities():
    """Return the stable contract used by the Waraba compatibility probe."""
    client = get_flow_client()
    return {
        "contract_version": WARABA_CONTRACT_VERSION,
        "flowkit_version": FLOWKIT_VERSION,
        "provider": "google-flow-via-flowkit",
        "extension_connected": client.connected,
        "features": {
            "generate_image": True,
            "generate_image_with_reference": True,
            "generate_video": True,
            "recover_video_without_generation": True,
            "get_credits": True,
            "queued_character_image": True,
            "upload_image": True,
            "get_media": True,
            "create_project": True,
        },
        "limits": {
            "max_outputs_per_generation": 1,
            "max_concurrent_requests": MAX_CONCURRENT_REQUESTS,
            "aspect_ratios": list(IMAGE_ASPECT_RATIOS),
            "max_video_outputs_per_generation": 1,
            "video_aspect_ratios": ["16:9"],
            "video_durations_seconds": [8],
        },
        "image_models": {
            "default_alias": "NANO_BANANA_PRO",
            "default_provider_id": IMAGE_MODELS["NANO_BANANA_PRO"],
        },
        "video_models": {
            "PAYGATE_TIER_ONE": {
                "frame_2_video": {
                    "16:9": VIDEO_MODELS["PAYGATE_TIER_ONE"]["frame_2_video"][
                        "VIDEO_ASPECT_RATIO_LANDSCAPE"
                    ],
                    "cost_credits": 20,
                }
            }
        },
        "output_urls_are_ephemeral": True,
    }


@router.post("/images/generate")
async def generate_image(body: WarabaImageGenerationRequest):
    """Generate exactly one image and normalize Flow's response."""
    client = get_flow_client()
    if not client.connected:
        raise HTTPException(
            503,
            {
                "code": "PROVIDER_UNAVAILABLE",
                "message": "FlowKit extension is not connected",
                "retryable": True,
            },
        )
    provider_aspect_ratio = IMAGE_ASPECT_RATIOS[body.aspect_ratio]
    for media_id in body.reference_media_ids:
        try:
            UUID(media_id)
        except ValueError as error:
            raise HTTPException(422, "reference_media_ids must contain UUIDs") from error
    generation_args = {
        "prompt": body.prompt,
        "project_id": body.project_id,
        "aspect_ratio": provider_aspect_ratio,
        "user_paygate_tier": body.paygate_tier,
    }
    if body.reference_media_ids:
        generation_args["character_media_ids"] = body.reference_media_ids
    result = await client.generate_images(**generation_args)
    if _is_error(result):
        raise HTTPException(
            502,
            {
                "code": "GENERATION_FAILED",
                "message": str(result.get("error") or result.get("data", "Flow failed")),
                "retryable": False,
            },
        )
    media_id = _extract_media_id(result, "GENERATE_IMAGE")
    download_url = _extract_output_url(result, "GENERATE_IMAGE")
    if not media_id or not download_url:
        raise HTTPException(
            502,
            {
                "code": "CONTRACT_DRIFT",
                "message": "Flow returned no stable media ID or download URL",
                "retryable": False,
            },
        )
    return {
        "contract_version": WARABA_CONTRACT_VERSION,
        "trial_id": body.trial_id,
        "provider": "google-flow-via-flowkit",
        "model": IMAGE_MODELS["NANO_BANANA_PRO"],
        "requested_aspect_ratio": body.aspect_ratio,
        "provider_aspect_ratio": provider_aspect_ratio,
        "media_id": media_id,
        "download_url": download_url,
    }


@router.post("/images/upload-reference")
async def upload_reference(body: WarabaReferenceUploadRequest):
    """Upload one allow-listed local image and normalize its stable UUID."""
    upload_path = validate_upload_path(body.file_path)
    client = get_flow_client()
    if not client.connected:
        raise HTTPException(
            503,
            {
                "code": "PROVIDER_UNAVAILABLE",
                "message": "FlowKit extension is not connected",
                "retryable": True,
            },
        )
    try:
        image_bytes = upload_path.read_bytes()
    except OSError as error:
        raise HTTPException(400, "Unable to read reference image") from error
    mime_type = mimetypes.guess_type(upload_path.name)[0] or "image/png"
    result = await client.upload_image(
        base64.b64encode(image_bytes).decode("ascii"),
        mime_type=mime_type,
        project_id=body.project_id,
        file_name=Path(upload_path).name,
    )
    if _is_error(result):
        raise HTTPException(
            502,
            {
                "code": "REFERENCE_UPLOAD_FAILED",
                "message": str(result.get("error") or result.get("data", "Flow failed")),
                "retryable": False,
            },
        )
    media_id = result.get("_mediaId") or _extract_media_id(result, "GENERATE_IMAGE")
    try:
        UUID(str(media_id))
    except ValueError as error:
        raise HTTPException(
            502,
            {
                "code": "CONTRACT_DRIFT",
                "message": "Flow returned no stable reference media UUID",
                "retryable": False,
            },
        ) from error
    return {
        "contract_version": WARABA_CONTRACT_VERSION,
        "provider": "google-flow-via-flowkit",
        "media_id": str(media_id),
    }


@router.post("/videos/generate")
async def generate_video(body: WarabaVideoGenerationRequest):
    """Generate exactly one cost-capped, human-authorized evaluation video."""
    client = get_flow_client()
    if not client.connected:
        raise HTTPException(503, "FlowKit extension is not connected")
    try:
        UUID(body.start_image_media_id)
    except ValueError as error:
        raise HTTPException(422, "start_image_media_id must be a UUID") from error

    model = VIDEO_MODELS[body.paygate_tier]["frame_2_video"][
        "VIDEO_ASPECT_RATIO_LANDSCAPE"
    ]
    if model != body.authorization.authorized_model:
        raise HTTPException(409, "authorized video model no longer matches active model")

    before_result = await client.get_credits()
    before_data = before_result.get("data", before_result)
    credits_before = before_data.get("credits")
    if (
        credits_before != body.authorization.expected_credits_before
        or before_data.get("userPaygateTier") != body.paygate_tier
    ):
        raise HTTPException(409, "credit or paygate snapshot changed before generation")

    _consume_video_authorization(
        body.authorization.decision_id,
        body.pilot_id,
    )

    result = await client.generate_video(
        start_image_media_id=body.start_image_media_id,
        prompt=body.prompt,
        project_id=body.project_id,
        scene_id=body.pilot_id,
        aspect_ratio="VIDEO_ASPECT_RATIO_LANDSCAPE",
        user_paygate_tier=body.paygate_tier,
    )
    if _is_error(result):
        raise HTTPException(502, "Flow video generation failed")
    try:
        submission = capture_video_submission(
            result,
            decision_id=body.authorization.decision_id,
            pilot_id=body.pilot_id,
        )
        resolved = await resolve_video_submission(
            client,
            submission,
            timeout_seconds=VIDEO_POLL_TIMEOUT,
            poll_interval_seconds=VIDEO_POLL_INTERVAL,
        )
    except TimeoutError as error:
        raise HTTPException(504, str(error)) from error
    except VideoSubmissionContractError as error:
        raise HTTPException(502, str(error)) from error
    media_id = resolved.media_id
    download_url = resolved.provider_url or (
        f"http://{API_HOST}:{API_PORT}/api/waraba/v1/videos/content/"
        f"{body.authorization.decision_id}"
    )
    try:
        UUID(str(media_id))
    except ValueError as error:
        raise HTTPException(502, "Flow returned no stable video media UUID") from error
    if not download_url:
        raise HTTPException(502, "Flow returned no video download URL")

    after_result = await client.get_credits()
    after_data = after_result.get("data", after_result)
    credits_after = after_data.get("credits")
    if not isinstance(credits_after, int) or credits_after > credits_before:
        raise HTTPException(502, "Flow returned an invalid post-generation credit balance")
    return _video_result_payload(
        pilot_id=body.pilot_id,
        authorization=body.authorization,
        model=model,
        media_id=str(media_id),
        download_url=download_url,
        credits_after=credits_after,
    )


@router.post("/videos/recover")
async def recover_video(body: WarabaVideoRecoveryRequest):
    """Resume one consumed submission without invoking video generation."""
    client = get_flow_client()
    if not client.connected:
        raise HTTPException(503, "FlowKit extension is not connected")
    model = VIDEO_MODELS["PAYGATE_TIER_ONE"]["frame_2_video"][
        "VIDEO_ASPECT_RATIO_LANDSCAPE"
    ]
    if model != body.authorization.authorized_model:
        raise HTTPException(409, "authorized video model no longer matches active model")
    _assert_consumed_video_authorization(
        body.authorization.decision_id,
        body.pilot_id,
    )
    try:
        submission = load_video_submission(
            decision_id=body.authorization.decision_id,
            pilot_id=body.pilot_id,
        )
        resolved = await resolve_video_submission(
            client,
            submission,
            timeout_seconds=VIDEO_POLL_TIMEOUT,
            poll_interval_seconds=VIDEO_POLL_INTERVAL,
        )
    except TimeoutError as error:
        raise HTTPException(504, str(error)) from error
    except VideoSubmissionContractError as error:
        raise HTTPException(409, str(error)) from error
    media_id = resolved.media_id
    try:
        UUID(str(media_id))
    except ValueError as error:
        raise HTTPException(502, "Flow returned no stable video media UUID") from error
    download_url = resolved.provider_url or (
        f"http://{API_HOST}:{API_PORT}/api/waraba/v1/videos/content/"
        f"{body.authorization.decision_id}"
    )
    credit_result = await client.get_credits()
    credit_data = credit_result.get("data", credit_result)
    credits_after = credit_data.get("credits")
    if not isinstance(credits_after, int):
        raise HTTPException(502, "Flow returned an invalid current credit balance")
    return _video_result_payload(
        pilot_id=body.pilot_id,
        authorization=body.authorization,
        model=model,
        media_id=str(media_id),
        download_url=download_url,
        credits_after=credits_after,
    )


@router.get("/videos/content/{decision_id}")
async def get_video_content(decision_id: str):
    """Serve only a locally resolved workflow MP4 through the secured seam."""
    if not re.fullmatch(r"DEC-[A-Z0-9][A-Z0-9_-]{2,127}", decision_id):
        raise HTTPException(422, "invalid video authorization ID")
    path = video_content_path(decision_id)
    if not path.is_file():
        raise HTTPException(404, "resolved video content not found")
    return FileResponse(path, media_type="video/mp4", filename=f"{decision_id}.mp4")
