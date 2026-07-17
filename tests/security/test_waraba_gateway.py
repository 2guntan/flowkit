"""Security contract for the Waraba-facing HTTP seam."""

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
        "flowkit_version": "1.1.0-waraba.1",
        "provider": "google-flow-via-flowkit",
        "extension_connected": True,
        "features": {
            "generate_image": True,
            "queued_character_image": True,
            "upload_image": True,
            "get_media": True,
            "create_project": True,
        },
        "limits": {
            "max_outputs_per_generation": 1,
            "max_concurrent_requests": 5,
            "orientations": ["PORTRAIT", "LANDSCAPE"],
        },
        "image_models": {
            "default_alias": "NANO_BANANA_PRO",
            "default_provider_id": "GEM_PIX_2",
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
            "orientation": "PORTRAIT",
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
        "media_id": media_id,
        "download_url": f"https://images.example/{media_id}.png",
    }
    assert flow_client.calls == [
        {
            "prompt": "Create exactly one character portrait.",
            "project_id": "flow-project-123",
            "aspect_ratio": "IMAGE_ASPECT_RATIO_PORTRAIT",
            "user_paygate_tier": "PAYGATE_TIER_ONE",
        }
    ]
