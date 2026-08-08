from app.services.secrets_detector import detect_secrets, shannon_entropy

# A genuinely high-entropy (pseudo-random) 32-char token, not a real secret.
HIGH_ENTROPY_TOKEN = "kX9pQ2vL8mN4rT6wY1zA3bC5dE7fG0hJ"


def test_shannon_entropy_low_for_repetitive_string():
    assert shannon_entropy("aaaaaaaa") == 0.0


def test_shannon_entropy_high_for_random_looking_string():
    assert shannon_entropy(HIGH_ENTROPY_TOKEN) > 4.0


def test_detects_aws_access_key():
    source = 'AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\n'
    matches = detect_secrets(source)

    assert any(m.kind == "aws_access_key_id" and m.confidence == "critical" for m in matches)


def test_detects_private_key_header():
    source = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQ...\n"
    matches = detect_secrets(source)

    assert any(m.kind == "private_key_header" for m in matches)


def test_detects_high_entropy_password_assignment():
    source = f'password = "{HIGH_ENTROPY_TOKEN}"\n'
    matches = detect_secrets(source)

    assert any(m.kind == "hardcoded_secret_assignment" and m.confidence == "high" for m in matches)


def test_ignores_low_entropy_placeholder_assignment():
    source = 'password = "changeme"\n'
    matches = detect_secrets(source)

    assert matches == []


def test_redacts_matched_value():
    source = 'AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\n'
    matches = detect_secrets(source)

    assert "AKIAIOSFODNN7EXAMPLE" not in matches[0].redacted
    assert matches[0].redacted.startswith("AKIA")


def test_clean_source_has_no_matches():
    assert detect_secrets("def add(a, b):\n    return a + b\n") == []
