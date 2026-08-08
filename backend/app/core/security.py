import hashlib
import hmac


def verify_github_signature(payload: bytes, signature_header: str | None, secret: str) -> bool:
    """Validate a GitHub webhook's X-Hub-Signature-256 header.

    GitHub sends the header as "sha256=<hexdigest>" of an HMAC-SHA256 over the
    raw request body, keyed with the per-repo webhook secret.
    """
    if not signature_header or not signature_header.startswith("sha256="):
        return False

    expected_digest = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    received_digest = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected_digest, received_digest)
