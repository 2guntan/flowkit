"""Security contract for the Waraba-facing HTTP seam."""

import base64
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.main import app


client = TestClient(app)


def test_waraba_gateway_rejects_missing_key(monkeypatch):
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")

    response = client.get("/api/waraba/v1/capabilities")

    assert response.status_code == 401
    assert response.json() == {"detail": "Missing Waraba local API key"}


def test_waraba_gateway_rejects_wrong_key(monkeypatch):
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")

    response = client.get(
        "/api/waraba/v1/capabilities",
        headers={"X-Waraba-Key": "wrong-secret"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Invalid Waraba local API key"}


def test_untrusted_browser_origin_is_not_allowed():
    response = client.options(
        "/api/waraba/v1/capabilities",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "X-Waraba-Key",
        },
    )

    assert response.headers.get("access-control-allow-origin") is None


def test_authenticated_capabilities_are_stable_and_machine_readable(monkeypatch):
    import agent.api.waraba as waraba_api

    class ConnectedClient:
        connected = True

    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: ConnectedClient())

    response = client.get(
        "/api/waraba/v1/capabilities",
        headers={"X-Waraba-Key": "test-waraba-secret"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "contract_version": "waraba-flowkit/v1",
        "flowkit_version": "1.4.1-waraba.1",
        "provider": "google-flow-via-flowkit",
        "extension_connected": True,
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
            "max_concurrent_requests": 5,
            "aspect_ratios": ["16:9", "4:3", "1:1", "3:4", "9:16"],
            "max_video_outputs_per_generation": 1,
            "video_aspect_ratios": ["16:9"],
            "video_durations_seconds": [8],
        },
        "image_models": {
            "default_alias": "NANO_BANANA_PRO",
            "default_provider_id": "GEM_PIX_2",
        },
        "video_models": {
            "PAYGATE_TIER_ONE": {
                "frame_2_video": {
                    "16:9": "veo_3_1_i2v_s_fast",
                    "cost_credits": 20,
                }
            }
        },
        "output_urls_are_ephemeral": True,
    }


def test_health_and_capabilities_report_same_flowkit_version(monkeypatch):
    import agent.api.waraba as waraba_api

    class DisconnectedClient:
        connected = False
        ws_stats = {}

    disconnected = DisconnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: disconnected)
    monkeypatch.setattr("agent.main.get_flow_client", lambda: disconnected)

    health = client.get("/health").json()
    capabilities = client.get(
        "/api/waraba/v1/capabilities",
        headers={"X-Waraba-Key": "test-waraba-secret"},
    ).json()

    assert health["version"] == capabilities["flowkit_version"]


def test_authenticated_image_generation_returns_one_normalized_asset(monkeypatch):
    import agent.api.waraba as waraba_api

    media_id = "550e8400-e29b-41d4-a716-446655440000"

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.calls = []

        async def generate_images(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "data": {
                    "media": [
                        {
                            "name": media_id,
                            "image": {
                                "generatedImage": {
                                    "mediaId": media_id,
                                    "fifeUrl": f"https://images.example/{media_id}.png",
                                }
                            },
                        }
                    ]
                }
            }

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)

    response = client.post(
        "/api/waraba/v1/images/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "trial_id": "TRI-0001-01",
            "project_id": "flow-project-123",
            "prompt": "Create exactly one character portrait.",
            "aspect_ratio": "3:4",
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "contract_version": "waraba-flowkit/v1",
        "trial_id": "TRI-0001-01",
        "provider": "google-flow-via-flowkit",
        "model": "GEM_PIX_2",
        "requested_aspect_ratio": "3:4",
        "provider_aspect_ratio": "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR",
        "media_id": media_id,
        "download_url": f"https://images.example/{media_id}.png",
    }
    assert flow_client.calls == [
        {
            "prompt": "Create exactly one character portrait.",
            "project_id": "flow-project-123",
            "aspect_ratio": "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR",
            "user_paygate_tier": "PAYGATE_TIER_ONE",
        }
    ]


@pytest.mark.parametrize(
    ("requested_ratio", "provider_ratio"),
    [
        ("16:9", "IMAGE_ASPECT_RATIO_LANDSCAPE"),
        ("4:3", "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE"),
        ("1:1", "IMAGE_ASPECT_RATIO_SQUARE"),
        ("3:4", "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR"),
        ("9:16", "IMAGE_ASPECT_RATIO_PORTRAIT"),
    ],
)
def test_authenticated_image_generation_preserves_each_exact_ratio(
    monkeypatch,
    requested_ratio,
    provider_ratio,
):
    import agent.api.waraba as waraba_api

    media_id = "550e8400-e29b-41d4-a716-446655440000"

    class ConnectedClient:
        connected = True

        async def generate_images(self, **kwargs):
            assert kwargs["aspect_ratio"] == provider_ratio
            return {
                "data": {
                    "media": [{
                        "name": media_id,
                        "image": {"generatedImage": {
                            "mediaId": media_id,
                            "fifeUrl": f"https://images.example/{media_id}.png",
                        }},
                    }]
                }
            }

    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: ConnectedClient())

    response = client.post(
        "/api/waraba/v1/images/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "trial_id": "TRI-RATIO-01",
            "project_id": "flow-project-123",
            "prompt": "Create one image.",
            "aspect_ratio": requested_ratio,
            "output_count": 1,
        },
    )

    assert response.status_code == 200
    assert response.json()["requested_aspect_ratio"] == requested_ratio
    assert response.json()["provider_aspect_ratio"] == provider_ratio


def test_authenticated_reference_generation_forwards_one_uuid(monkeypatch):
    import agent.api.waraba as waraba_api

    output_media_id = "550e8400-e29b-41d4-a716-446655440000"
    reference_media_id = "49c2d810-88cb-467c-b2a6-385c48fd6507"

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.calls = []

        async def generate_images(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "data": {
                    "media": [
                        {
                            "name": output_media_id,
                            "image": {
                                "generatedImage": {
                                    "mediaId": output_media_id,
                                    "fifeUrl": f"https://images.example/{output_media_id}.png",
                                }
                            },
                        }
                    ]
                }
            }

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)

    response = client.post(
        "/api/waraba/v1/images/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "trial_id": "TRI-0002-01",
            "project_id": "flow-project-123",
            "prompt": "Refine the approved direction.",
            "aspect_ratio": "3:4",
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
            "reference_media_ids": [reference_media_id],
        },
    )

    assert response.status_code == 200
    assert flow_client.calls[0]["character_media_ids"] == [reference_media_id]


def test_authenticated_reference_upload_returns_normalized_uuid(monkeypatch):
    import agent.api.waraba as waraba_api

    reference_media_id = "49c2d810-88cb-467c-b2a6-385c48fd6507"

    class ConnectedClient:
        connected = True

        async def upload_image(self, image_b64, **kwargs):
            assert image_b64
            return {"_mediaId": reference_media_id, "data": {"ok": True}}

    with tempfile.TemporaryDirectory() as directory:
        image_path = Path(directory) / "reference.jpg"
        image_path.write_bytes(b"\xff\xd8\xfftest")
        monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
        monkeypatch.setenv("FLOWKIT_UPLOAD_ROOTS", directory)
        monkeypatch.setattr(waraba_api, "get_flow_client", lambda: ConnectedClient())

        response = client.post(
            "/api/waraba/v1/images/upload-reference",
            headers={"X-Waraba-Key": "test-waraba-secret"},
            json={
                "project_id": "flow-project-123",
                "file_path": str(image_path),
            },
        )

    assert response.status_code == 200
    assert response.json()["media_id"] == reference_media_id
    assert response.json()["contract_version"] == "waraba-flowkit/v1"


def test_video_generation_requires_explicit_spend_authorization(monkeypatch):
    import agent.api.waraba as waraba_api

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.calls = []

        async def generate_video(self, **kwargs):
            self.calls.append(kwargs)
            raise AssertionError("provider must not be called without authorization")

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)

    response = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "pilot_id": "VID-SC005-MOTION-PILOT-01",
            "project_id": "flow-project-123",
            "prompt": "One governed eight-second motion pilot.",
            "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
            "aspect_ratio": "16:9",
            "duration_seconds": 8,
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
        },
    )

    assert response.status_code == 422
    assert flow_client.calls == []


def test_authorized_video_generation_returns_one_costed_asset(monkeypatch, tmp_path):
    import agent.api.waraba as waraba_api

    media_id = "550e8400-e29b-41d4-a716-446655440000"

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.calls = []
            self.credit_reads = 0

        async def get_credits(self):
            self.credit_reads += 1
            credits = 960 if self.credit_reads == 1 else 940
            return {
                "data": {
                    "credits": credits,
                    "subscriptionCredits": credits,
                    "userPaygateTier": "PAYGATE_TIER_ONE",
                    "serviceTier": "SERVICE_TIER_INTERMEDIATE",
                }
            }

        async def generate_video(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "data": {
                    "operations": [{
                        "status": "MEDIA_GENERATION_STATUS_SUCCESSFUL",
                        "operation": {
                            "name": "operations/video-123",
                            "metadata": {"video": {
                                "mediaId": media_id,
                                "fifeUrl": f"https://video.example/{media_id}.mp4",
                            }},
                        },
                    }]
                }
            }

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setenv("FLOW_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)

    response = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "pilot_id": "VID-SC005-MOTION-PILOT-01",
            "project_id": "flow-project-123",
            "prompt": "One governed eight-second motion pilot.",
            "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
            "aspect_ratio": "16:9",
            "duration_seconds": 8,
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
            "authorization": {
                "decision_id": "DEC-SC005-VIDEO-PILOT-01",
                "decision": "AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY",
                "expected_credits_before": 960,
                "max_cost_credits": 20,
                "authorized_model": "veo_3_1_i2v_s_fast",
                "no_retry": True,
                "upscale": False,
            },
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "contract_version": "waraba-flowkit/v1",
        "pilot_id": "VID-SC005-MOTION-PILOT-01",
        "provider": "google-flow-via-flowkit",
        "model": "veo_3_1_i2v_s_fast",
        "requested_aspect_ratio": "16:9",
        "provider_aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "duration_seconds": 8,
        "output_count": 1,
        "media_id": media_id,
        "download_url": f"https://video.example/{media_id}.mp4",
        "credits_before": 960,
        "credits_after": 940,
        "actual_cost_credits": 20,
        "max_cost_credits": 20,
        "authorization_id": "DEC-SC005-VIDEO-PILOT-01",
    }
    assert flow_client.credit_reads == 2
    assert flow_client.calls == [{
        "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
        "prompt": "One governed eight-second motion pilot.",
        "project_id": "flow-project-123",
        "scene_id": "VID-SC005-MOTION-PILOT-01",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "user_paygate_tier": "PAYGATE_TIER_ONE",
    }]


def test_authorized_video_generation_polls_the_single_operation(monkeypatch, tmp_path):
    import agent.api.waraba as waraba_api

    media_id = "550e8400-e29b-41d4-a716-446655440000"
    pending_operation = {
        "status": "MEDIA_GENERATION_STATUS_PENDING",
        "operation": {"name": "operations/video-123"},
    }

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.credit_reads = 0
            self.polls = []

        async def get_credits(self):
            self.credit_reads += 1
            credits = 960 if self.credit_reads == 1 else 940
            return {"data": {
                "credits": credits,
                "userPaygateTier": "PAYGATE_TIER_ONE",
                "serviceTier": "SERVICE_TIER_INTERMEDIATE",
            }}

        async def generate_video(self, **kwargs):
            return {"data": {"operations": [pending_operation]}}

        async def check_video_status(self, operations):
            self.polls.append(operations)
            return {"data": {"operations": [{
                "status": "MEDIA_GENERATION_STATUS_SUCCESSFUL",
                "operation": {
                    "name": "operations/video-123",
                    "metadata": {"video": {
                        "mediaId": media_id,
                        "fifeUrl": f"https://video.example/{media_id}.mp4",
                    }},
                },
            }]}}

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setenv("FLOW_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)

    response = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "pilot_id": "VID-SC005-MOTION-PILOT-01",
            "project_id": "flow-project-123",
            "prompt": "One governed eight-second motion pilot.",
            "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
            "aspect_ratio": "16:9",
            "duration_seconds": 8,
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
            "authorization": {
                "decision_id": "DEC-SC005-VIDEO-PILOT-01",
                "decision": "AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY",
                "expected_credits_before": 960,
                "max_cost_credits": 20,
                "authorized_model": "veo_3_1_i2v_s_fast",
                "no_retry": True,
                "upscale": False,
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["media_id"] == media_id
    assert flow_client.polls == [[pending_operation]]


def test_authorized_video_generation_normalizes_workflow_schema(monkeypatch, tmp_path):
    import agent.api.waraba as waraba_api

    media_id = "550e8400-e29b-41d4-a716-446655440000"
    video_bytes = b"\x00\x00\x00\x18ftypmp42waraba-workflow-video"

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.credit_reads = 0
            self.generate_calls = 0
            self.media_reads = []

        async def get_credits(self):
            self.credit_reads += 1
            credits = 960 if self.credit_reads == 1 else 940
            return {"data": {
                "credits": credits,
                "userPaygateTier": "PAYGATE_TIER_ONE",
                "serviceTier": "SERVICE_TIER_INTERMEDIATE",
            }}

        async def generate_video(self, **kwargs):
            self.generate_calls += 1
            return {"data": {"workflows": [{
                "name": "workflows/video-123",
                "metadata": {"primaryMediaId": media_id},
            }]}}

        async def get_media(self, requested_media_id):
            self.media_reads.append(requested_media_id)
            return {
                "status": 200,
                "data": {
                    "name": media_id,
                    "video": {
                        "encodedVideo": base64.b64encode(video_bytes).decode("ascii"),
                    },
                },
            }

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setenv("FLOW_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)
    response = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "pilot_id": "VID-SC005-MOTION-PILOT-01",
            "project_id": "flow-project-123",
            "prompt": "One governed eight-second motion pilot.",
            "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
            "aspect_ratio": "16:9",
            "duration_seconds": 8,
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
            "authorization": {
                "decision_id": "DEC-SC005-VIDEO-PILOT-WORKFLOW-01",
                "decision": "AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY",
                "expected_credits_before": 960,
                "max_cost_credits": 20,
                "authorized_model": "veo_3_1_i2v_s_fast",
                "no_retry": True,
                "upscale": False,
            },
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["media_id"] == media_id
    assert payload["download_url"].endswith(
        "/api/waraba/v1/videos/content/DEC-SC005-VIDEO-PILOT-WORKFLOW-01"
    )
    assert flow_client.generate_calls == 1
    assert flow_client.media_reads == [media_id]
    submission = (
        tmp_path
        / "waraba-video-submissions"
        / "DEC-SC005-VIDEO-PILOT-WORKFLOW-01.json"
    )
    assert submission.is_file()
    assert '"schema": "workflows"' in submission.read_text()

    download = client.get(
        payload["download_url"],
        headers={"X-Waraba-Key": "test-waraba-secret"},
    )
    assert download.status_code == 200
    assert download.content == video_bytes

    recovery = client.post(
        "/api/waraba/v1/videos/recover",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "pilot_id": "VID-SC005-MOTION-PILOT-01",
            "authorization": {
                "decision_id": "DEC-SC005-VIDEO-PILOT-WORKFLOW-01",
                "decision": "AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY",
                "expected_credits_before": 960,
                "max_cost_credits": 20,
                "authorized_model": "veo_3_1_i2v_s_fast",
                "no_retry": True,
                "upscale": False,
            },
        },
    )
    assert recovery.status_code == 200
    assert recovery.json()["media_id"] == media_id
    assert recovery.json()["actual_cost_credits"] == 20
    assert flow_client.generate_calls == 1
    assert flow_client.media_reads == [media_id]


def test_video_generation_aborts_when_credit_snapshot_changed(monkeypatch):
    import agent.api.waraba as waraba_api

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.generate_calls = 0

        async def get_credits(self):
            return {"data": {
                "credits": 959,
                "userPaygateTier": "PAYGATE_TIER_ONE",
                "serviceTier": "SERVICE_TIER_INTERMEDIATE",
            }}

        async def generate_video(self, **kwargs):
            self.generate_calls += 1
            raise AssertionError("changed preflight must block generation")

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)

    response = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json={
            "pilot_id": "VID-SC005-MOTION-PILOT-01",
            "project_id": "flow-project-123",
            "prompt": "One governed eight-second motion pilot.",
            "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
            "aspect_ratio": "16:9",
            "duration_seconds": 8,
            "output_count": 1,
            "paygate_tier": "PAYGATE_TIER_ONE",
            "authorization": {
                "decision_id": "DEC-SC005-VIDEO-PILOT-01",
                "decision": "AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY",
                "expected_credits_before": 960,
                "max_cost_credits": 20,
                "authorized_model": "veo_3_1_i2v_s_fast",
                "no_retry": True,
                "upscale": False,
            },
        },
    )

    assert response.status_code == 409
    assert flow_client.generate_calls == 0


def test_video_authorization_cannot_be_replayed(monkeypatch, tmp_path):
    import agent.api.waraba as waraba_api

    media_id = "550e8400-e29b-41d4-a716-446655440000"

    class ConnectedClient:
        connected = True

        def __init__(self):
            self.generate_calls = 0

        async def get_credits(self):
            return {"data": {
                "credits": 960,
                "userPaygateTier": "PAYGATE_TIER_ONE",
                "serviceTier": "SERVICE_TIER_INTERMEDIATE",
            }}

        async def generate_video(self, **kwargs):
            self.generate_calls += 1
            return {"data": {"operations": [{
                "status": "MEDIA_GENERATION_STATUS_SUCCESSFUL",
                "operation": {
                    "name": "operations/video-123",
                    "metadata": {"video": {
                        "mediaId": media_id,
                        "fifeUrl": f"https://video.example/{media_id}.mp4",
                    }},
                },
            }]}}

    flow_client = ConnectedClient()
    monkeypatch.setenv("WARABA_LOCAL_API_KEY", "test-waraba-secret")
    monkeypatch.setenv("FLOW_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(waraba_api, "get_flow_client", lambda: flow_client)
    request = {
        "pilot_id": "VID-SC005-MOTION-PILOT-01",
        "project_id": "flow-project-123",
        "prompt": "One governed eight-second motion pilot.",
        "start_image_media_id": "49c2d810-88cb-467c-b2a6-385c48fd6507",
        "aspect_ratio": "16:9",
        "duration_seconds": 8,
        "output_count": 1,
        "paygate_tier": "PAYGATE_TIER_ONE",
        "authorization": {
            "decision_id": "DEC-SC005-VIDEO-PILOT-REPLAY-01",
            "decision": "AUTHORIZE_ONE_SC005_MOTION_PILOT_MAX_20_CREDITS_NO_RETRY",
            "expected_credits_before": 960,
            "max_cost_credits": 20,
            "authorized_model": "veo_3_1_i2v_s_fast",
            "no_retry": True,
            "upscale": False,
        },
    }

    first = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json=request,
    )
    replay = client.post(
        "/api/waraba/v1/videos/generate",
        headers={"X-Waraba-Key": "test-waraba-secret"},
        json=request,
    )

    assert first.status_code == 200
    assert replay.status_code == 409
    assert replay.json()["detail"] == "video authorization was already consumed"
    assert flow_client.generate_calls == 1
