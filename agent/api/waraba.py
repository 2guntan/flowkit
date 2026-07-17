"""Stable, authenticated interface exposed to the Waraba runtime."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from agent.config import (
    FLOWKIT_VERSION,
    IMAGE_MODELS,
    MAX_CONCURRENT_REQUESTS,
    WARABA_CONTRACT_VERSION,
)
from agent.security import require_waraba_key
from agent.services.flow_client import get_flow_client
from agent.worker._parsing import _extract_media_id, _extract_output_url, _is_error


router = APIRouter(
    prefix="/waraba/v1",
    tags=["waraba"],
    dependencies=[Depends(require_waraba_key)],
)


class WarabaImageGenerationRequest(BaseModel):
    trial_id: str = Field(pattern=r"^TRI-[A-Z0-9][A-Z0-9_-]{2,63}$")
    project_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=20_000)
    orientation: Literal["PORTRAIT", "LANDSCAPE"]
    output_count: Literal[1] = 1
    paygate_tier: Literal["PAYGATE_TIER_ONE", "PAYGATE_TIER_TWO"] = (
        "PAYGATE_TIER_ONE"
    )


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
            "queued_character_image": True,
            "upload_image": True,
            "get_media": True,
            "create_project": True,
        },
        "limits": {
            "max_outputs_per_generation": 1,
            "max_concurrent_requests": MAX_CONCURRENT_REQUESTS,
            "orientations": ["PORTRAIT", "LANDSCAPE"],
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
    aspect_ratio = (
        "IMAGE_ASPECT_RATIO_PORTRAIT"
        if body.orientation == "PORTRAIT"
        else "IMAGE_ASPECT_RATIO_LANDSCAPE"
    )
    result = await client.generate_images(
        prompt=body.prompt,
        project_id=body.project_id,
        aspect_ratio=aspect_ratio,
        user_paygate_tier=body.paygate_tier,
    )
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
        "media_id": media_id,
        "download_url": download_url,
    }
