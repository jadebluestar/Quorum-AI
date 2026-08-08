from app.services.deterministic_fixes import generate_deterministic_fix

WEAK_HASH_LINE = "    return hashlib.md5(password.encode()).hexdigest()"
UNSAFE_YAML_LINE = "    return yaml.load(raw_yaml)"
CERT_VERIFY_LINE = "    return requests.get(url, verify=False)"
COMMAND_INJECTION_LINE = "    subprocess.call(cmd, shell=True)"


def test_weak_hash_md5_fixed_to_sha256():
    diff = generate_deterministic_fix("B324", WEAK_HASH_LINE)
    assert diff == "-    return hashlib.md5(password.encode()).hexdigest()\n+    return hashlib.sha256(password.encode()).hexdigest()"


def test_weak_hash_sha1_via_b303_fixed_to_sha256():
    line = "    return hashlib.sha1(data).hexdigest()"
    diff = generate_deterministic_fix("B303", line)
    assert diff == "-    return hashlib.sha1(data).hexdigest()\n+    return hashlib.sha256(data).hexdigest()"


def test_unsafe_yaml_load_fixed_to_safe_load():
    diff = generate_deterministic_fix("B506", UNSAFE_YAML_LINE)
    assert diff == "-    return yaml.load(raw_yaml)\n+    return yaml.safe_load(raw_yaml)"


def test_disabled_cert_verify_fixed_by_removing_flag():
    diff = generate_deterministic_fix("B501", CERT_VERIFY_LINE)
    assert diff == "-    return requests.get(url, verify=False)\n+    return requests.get(url)"


def test_unmapped_test_id_returns_none():
    assert generate_deterministic_fix("B602", COMMAND_INJECTION_LINE) is None


def test_mapped_test_id_but_no_pattern_match_returns_none():
    # B324 maps to the weak-hash fixer, but this line has nothing to fix
    assert generate_deterministic_fix("B324", "    return hashlib.sha256(data).hexdigest()") is None
