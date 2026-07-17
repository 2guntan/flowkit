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
