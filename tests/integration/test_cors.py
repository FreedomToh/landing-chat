from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from landing_chat.bootstrap import Settings, create_app


@pytest.fixture
def sqlite_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAT_STORAGE", "sqlite")
    monkeypatch.setenv("CHAT_SQLITE_PATH", str(tmp_path / "chat.sqlite"))
    monkeypatch.setenv("CHAT_SECURE_COOKIE", "true")


def preflight(client: TestClient, origin: str):
    return client.options(
        "/api/chats",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )


@pytest.mark.usefixtures("sqlite_env")
def test_unset_allowlist_preserves_same_origin_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CORS_ALLOWED_HOSTS", raising=False)
    with TestClient(create_app(), base_url="https://api.example.com") as client:
        assert client.get("/api/messages").status_code == 200
        response = preflight(client, "https://example.com")
        assert response.status_code == 405
        assert "Access-Control-Allow-Origin" not in response.headers


@pytest.mark.usefixtures("sqlite_env")
def test_exact_origins_and_cookie_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "CORS_ALLOWED_HOSTS", " example.com ; http://localhost:5173 ; ; "
    )
    with TestClient(create_app(), base_url="https://api.example.com") as client:
        for origin in ("https://example.com", "http://localhost:5173"):
            response = preflight(client, origin)
            assert response.status_code == 200
            assert response.headers["Access-Control-Allow-Origin"] == origin
            assert response.headers["Access-Control-Allow-Credentials"] == "true"

        headers = {"Origin": "https://example.com"}
        history = client.get("/api/messages", headers=headers)
        assert history.status_code == 200
        assert history.headers["Access-Control-Allow-Origin"] == headers["Origin"]
        assert history.headers["Access-Control-Allow-Credentials"] == "true"
        assert "samesite=strict" in history.headers["Set-Cookie"].lower()

        response = client.post(
            "/api/chats",
            headers=headers,
            json={"name": "Visitor", "text": "Hello", "request_id": str(uuid4())},
        )
        assert response.status_code == 202
        assert response.headers["Access-Control-Allow-Origin"] == headers["Origin"]

        for origin in (
            "http://example.com",
            "https://example.com:8443",
            "https://example.com.evil.test",
            "http://localhost:5174",
            "null",
        ):
            response = preflight(client, origin)
            assert response.status_code == 400
            assert "Access-Control-Allow-Origin" not in response.headers
            history = client.get("/api/messages", headers={"Origin": origin})
            assert "Access-Control-Allow-Origin" not in history.headers


@pytest.mark.parametrize(
    "origin",
    ["*", "https://*.example.com", "https://example.com/api", "ftp://example.com"],
)
def test_invalid_cors_allowlist_is_rejected(
    monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    monkeypatch.setenv("CORS_ALLOWED_HOSTS", origin)
    with pytest.raises(ValidationError, match="CORS_ALLOWED_HOSTS"):
        Settings()
