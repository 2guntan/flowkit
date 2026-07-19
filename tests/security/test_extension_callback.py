"""Security contract for extension response callbacks."""

from fastapi.testclient import TestClient

import agent.main as main_module


client = TestClient(main_module.app)


def test_extension_callback_rejects_missing_secret(monkeypatch):
    monkeypatch.setattr(main_module, "_CALLBACK_SECRET", "callback-test-secret")

    response = client.post("/api/ext/callback", json={"id": "request-1"})

    assert response.status_code == 401
    assert response.json() == {"detail": "Missing callback secret"}


def test_extension_callback_rejects_wrong_secret(monkeypatch):
    monkeypatch.setattr(main_module, "_CALLBACK_SECRET", "callback-test-secret")

    response = client.post(
        "/api/ext/callback",
        json={"id": "request-1"},
        headers={"X-Callback-Secret": "wrong-secret"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Invalid callback secret"}


def test_extension_callback_accepts_matching_secret(monkeypatch):
    monkeypatch.setattr(main_module, "_CALLBACK_SECRET", "callback-test-secret")

    response = client.post(
        "/api/ext/callback",
        json={"id": "not-pending"},
        headers={"X-Callback-Secret": "callback-test-secret"},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": False, "reason": "no matching pending request"}
