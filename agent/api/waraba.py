"""Stable, authenticated interface exposed to the Waraba runtime."""

import base64
import mimetypes
from pathlib import Path
from uuid import UUID

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from agent.config import (
    FLOWKIT_VERSION,
    IMAGE_MODELS,
    MAX_CONCURRENT_REQUESTS,
    WARABA_CONTRACT_VERSION,
)
from agent.security import require_waraba_key, validate_upload_path
from agent.services.flow_client import get_flow_client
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
            "queued_character_image": True,
            "upload_image": True,
            "get_media": True,
            "create_project": True,
        },
        "limits": {
            "max_outputs_per_generation": 1,
            "max_concurrent_requests": MAX_CONCURRENT_REQUESTS,
            "aspect_ratios": list(IMAGE_ASPECT_RATIOS),
        },
        "image_models": {
            "default_alias": "NANO_BANANA_PRO",
            "default_provider_id": IMAGE_MODELS["NANO_BANANA_PRO"],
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
