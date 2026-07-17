"""Security contract for local files uploaded through FlowKit."""

from fastapi.testclient import TestClient

from agent.main import app


client = TestClient(app)


class ConnectedFlowClient:
    connected = True

    def __init__(self):
        self.upload_calls = []

    async def upload_image(self, image_b64, **kwargs):
        self.upload_calls.append((image_b64, kwargs))
        return {"_mediaId": "550e8400-e29b-41d4-a716-446655440000", "data": {}}


def test_upload_rejects_file_outside_configured_roots(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"not-readable-by-flowkit")
    monkeypatch.setenv("FLOWKIT_UPLOAD_ROOTS", str(allowed))

    response = client.post(
        "/api/flow/upload-image",
        json={"file_path": str(outside), "file_name": "outside.png"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Upload path is outside configured roots"}


def test_upload_rejects_symlink_that_escapes_configured_root(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    escaped_link = allowed / "escaped.png"
    escaped_link.symlink_to(outside)
    monkeypatch.setenv("FLOWKIT_UPLOAD_ROOTS", str(allowed))

    response = client.post(
        "/api/flow/upload-image",
        json={"file_path": str(escaped_link), "file_name": "escaped.png"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Upload path is outside configured roots"}


def test_upload_accepts_regular_file_inside_configured_root(tmp_path, monkeypatch):
    import agent.api.flow as flow_api

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    image = allowed / "candidate.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    fake_client = ConnectedFlowClient()
    monkeypatch.setenv("FLOWKIT_UPLOAD_ROOTS", str(allowed))
    monkeypatch.setattr(flow_api, "get_flow_client", lambda: fake_client)

    response = client.post(
        "/api/flow/upload-image",
        json={"file_path": str(image), "file_name": "candidate.png"},
    )

    assert response.status_code == 200
    assert response.json()["media_id"] == "550e8400-e29b-41d4-a716-446655440000"
    assert len(fake_client.upload_calls) == 1
