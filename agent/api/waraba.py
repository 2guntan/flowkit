"""Stable, authenticated interface exposed to the Waraba runtime."""

from fastapi import APIRouter, Depends

from agent.config import (
    FLOWKIT_VERSION,
    IMAGE_MODELS,
    MAX_CONCURRENT_REQUESTS,
    WARABA_CONTRACT_VERSION,
)
from agent.security import require_waraba_key
from agent.services.flow_client import get_flow_client


router = APIRouter(
    prefix="/waraba/v1",
    tags=["waraba"],
    dependencies=[Depends(require_waraba_key)],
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
