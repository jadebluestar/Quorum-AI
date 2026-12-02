import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from app.main import app
from app.core.config import settings

client = TestClient(app)


def _sign(payload_bytes: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode(), payload_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_webhook_accepts_valid_signature():
    body = json.dumps({"action": "opened", "repository": {"full_name": "acme/widgets"}}).encode()
    signature = _sign(body, settings.github_webhook_secret)

    response = client.post(
        "/webhook/github",
        content=body,
        headers={
            "X-Hub-Signature-256": signature,
            "X-GitHub-Event": "pull_request",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "received"


def test_webhook_rejects_invalid_signature():
    body = json.dumps({"action": "opened", "repository": {"full_name": "acme/widgets"}}).encode()
    bad_signature = _sign(body, "wrong-secret")

    response = client.post(
        "/webhook/github",
        content=body,
        headers={
            "X-Hub-Signature-256": bad_signature,
            "X-GitHub-Event": "pull_request",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 401


def test_webhook_rejects_missing_signature():
    body = json.dumps({"action": "opened"}).encode()

    response = client.post(
        "/webhook/github",
        content=body,
        headers={"X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
    )

    assert response.status_code == 401


def test_webhook_accepts_signed_ping_without_json_body():
    body = b""
    signature = _sign(body, settings.github_webhook_secret)

    response = client.post(
        "/webhook/github",
        content=body,
        headers={
            "X-Hub-Signature-256": signature,
            "X-GitHub-Event": "ping",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 200
    assert response.json()["event"] == "ping"
