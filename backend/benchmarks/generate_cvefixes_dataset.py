"""Generates benchmarks/datasets/cvefixes_style.json: a labeled stand-in for
a CVEfixes subset (see README note in that dataset file / TASKS.md W08 for
why — no network access to the real ~10GB CVEfixes SQLite dump was
attempted in this environment; the dataset here spans the same 8 CWE
classes CVEfixes samples typically cover, 5 parameterized variants each,
plus 10 clean/negative counterparts so precision is measurable and not
just recall).

Run: python benchmarks/generate_cvefixes_dataset.py
"""

import json
import os

OUTPUT_PATH = os.path.join(os.path.dirname(__file__), "datasets", "cvefixes_style.json")

samples = []


def add(sample_id, description, file_path, source, expected):
    samples.append(
        {"id": sample_id, "description": description, "file_path": file_path, "source": source, "expected": expected}
    )


# --- CWE-89 SQL injection (Bandit B608) -------------------------------------
for i, (table, column) in enumerate(
    [("users", "username"), ("orders", "customer_id"), ("products", "sku"), ("sessions", "token"), ("logs", "actor")]
):
    add(
        f"cve_sqli_{i+1}",
        "string-formatted SQL query",
        "db.py",
        f'def get_{table}_row(conn, {column}):\n'
        f'    query = "SELECT * FROM {table} WHERE {column} = \'%s\'" % {column}\n'
        f"    cursor = conn.cursor()\n"
        f"    cursor.execute(query)\n"
        f"    return cursor.fetchone()\n",
        {"category": "SECURITY", "line": 2, "cwe_id": "CWE-89"},
    )

# --- CWE-78 command injection (Bandit B602) ---------------------------------
for i, cmd in enumerate(["ls -la", "tar -cf out.tar .", "convert", "ffmpeg", "rsync"]):
    add(
        f"cve_cmdi_{i+1}",
        "subprocess call with shell=True",
        "shell_ops.py",
        f"import subprocess\n\n\ndef run_{i}(user_arg):\n    subprocess.call(\"{cmd} \" + user_arg, shell=True)\n",
        {"category": "SECURITY", "line": 4, "cwe_id": "CWE-78"},
    )

# --- CWE-502 insecure deserialization (Bandit B301) -------------------------
for i in range(5):
    add(
        f"cve_deser_{i+1}",
        "pickle.loads on untrusted data",
        "cache_backend.py",
        f"import pickle\n\n\ndef load_cached_{i}(raw_bytes):\n    return pickle.loads(raw_bytes)\n",
        {"category": "SECURITY", "line": 4, "cwe_id": "CWE-502"},
    )

# --- CWE-327 weak hash (Bandit B324/B303) -----------------------------------
for i, algo in enumerate(["md5", "sha1", "md5", "sha1", "md5"]):
    add(
        f"cve_weakhash_{i+1}",
        f"weak hash algorithm ({algo}) used for password hashing",
        "auth_hash.py",
        f"import hashlib\n\n\ndef hash_password_{i}(password):\n    return hashlib.{algo}(password.encode()).hexdigest()\n",
        {"category": "SECURITY", "line": 4, "cwe_id": "CWE-327"},
    )

# --- CWE-798 hardcoded secret (secrets_detector, not Bandit) ----------------
for i, (var, value) in enumerate(
    [
        ("aws_key", "AKIAIOSFODNN7EXAMPLE"),
        ("aws_key2", "AKIAJZ5DZ3XPY6L3ABCD"),
        ("api_token", "gh_p9K3mQ7xR2vL8nW4tY6zA1bC5dE0fH2jN"),
        ("api_token2", "gh_p9K3mQ7xR2vL8nW4tY6zA1bC5dE0fH2jK"),
        ("private_key", "-----BEGIN RSA PRIVATE KEY-----"),
    ]
):
    if "BEGIN" in value:
        source = f"def get_{var}():\n    key_header = \"{value}\"\n    return key_header\n"
    else:
        source = f'def get_{var}():\n    {var} = "{value}"\n    return {var}\n'
    add(
        f"cve_secret_{i+1}",
        "hardcoded credential",
        "config_defaults.py",
        source,
        {"category": "SECURITY", "line": 2, "cwe_id": "CWE-798"},
    )

# --- CWE-295 disabled certificate verification (Bandit B501) ----------------
for i in range(5):
    add(
        f"cve_certverify_{i+1}",
        "requests call with verify=False",
        "http_client.py",
        f"import requests\n\n\ndef fetch_{i}(url):\n    return requests.get(url, verify=False)\n",
        {"category": "SECURITY", "line": 4, "cwe_id": "CWE-295"},
    )

# --- CWE-20 unsafe YAML load (Bandit B506) ----------------------------------
for i in range(5):
    add(
        f"cve_yaml_{i+1}",
        "yaml.load without a safe Loader",
        "config_loader.py",
        f"import yaml\n\n\ndef load_config_{i}(raw_yaml):\n    return yaml.load(raw_yaml)\n",
        {"category": "SECURITY", "line": 4, "cwe_id": "CWE-20"},
    )

# --- CWE-94 Jinja2 autoescape disabled (Bandit B701) ------------------------
for i in range(5):
    add(
        f"cve_jinja_{i+1}",
        "Jinja2 Environment with autoescape=False",
        "templating.py",
        f"from jinja2 import Environment\n\n\ndef render_{i}(template_str, ctx):\n"
        f"    env = Environment(autoescape=False)\n"
        f"    return env.from_string(template_str).render(ctx)\n",
        {"category": "SECURITY", "line": 5, "cwe_id": "CWE-94"},
    )

# --- Negative/clean counterparts (one per category above, + 2 generic) -----
add(
    "clean_sqli",
    "parameterized query — the safe counterpart to cve_sqli_*",
    "db.py",
    "def get_users_row(conn, username):\n"
    '    cursor = conn.cursor()\n'
    '    cursor.execute("SELECT * FROM users WHERE username = %s", (username,))\n'
    "    return cursor.fetchone()\n",
    None,
)
add(
    "clean_cmdi",
    "subprocess call without shell=True — the safe counterpart to cve_cmdi_*",
    "shell_ops.py",
    "import subprocess\n\n\ndef run_clean(user_arg):\n    subprocess.call([\"ls\", \"-la\", user_arg])\n",
    None,
)
add(
    "clean_deser",
    "json instead of pickle — the safe counterpart to cve_deser_*",
    "cache_backend.py",
    "import json\n\n\ndef load_cached_clean(raw_bytes):\n    return json.loads(raw_bytes)\n",
    None,
)
add(
    "clean_hash",
    "sha256 instead of md5/sha1 — the safe counterpart to cve_weakhash_*",
    "auth_hash.py",
    "import hashlib\n\n\ndef hash_password_clean(password):\n    return hashlib.sha256(password.encode()).hexdigest()\n",
    None,
)
add(
    "clean_secret",
    "value read from environment, not hardcoded — the safe counterpart to cve_secret_*",
    "config_defaults.py",
    "import os\n\n\ndef get_api_token():\n    return os.environ[\"API_TOKEN\"]\n",
    None,
)
add(
    "clean_certverify",
    "requests call with default (verified) TLS — the safe counterpart to cve_certverify_*",
    "http_client.py",
    "import requests\n\n\ndef fetch_clean(url):\n    return requests.get(url)\n",
    None,
)
add(
    "clean_yaml",
    "yaml.safe_load — the safe counterpart to cve_yaml_*",
    "config_loader.py",
    "import yaml\n\n\ndef load_config_clean(raw_yaml):\n    return yaml.safe_load(raw_yaml)\n",
    None,
)
add(
    "clean_jinja",
    "Jinja2 Environment with autoescape=True — the safe counterpart to cve_jinja_*",
    "templating.py",
    "from jinja2 import Environment\n\n\ndef render_clean(template_str, ctx):\n"
    "    env = Environment(autoescape=True)\n"
    "    return env.from_string(template_str).render(ctx)\n",
    None,
)
add(
    "clean_generic_1",
    "plain arithmetic helper, nothing security-relevant",
    "math_utils.py",
    "def add(a, b):\n    return a + b\n",
    None,
)
add(
    "clean_generic_2",
    "plain string helper, nothing security-relevant",
    "text_utils.py",
    "def normalize_whitespace(text):\n    return \" \".join(text.split())\n",
    None,
)

assert len(samples) == 50, f"expected 50 samples, got {len(samples)}"
assert sum(1 for s in samples if s["expected"] is None) == 10
assert sum(1 for s in samples if s["expected"] is not None) == 40

with open(OUTPUT_PATH, "w") as f:
    json.dump(samples, f, indent=2)

print(f"Wrote {len(samples)} samples to {OUTPUT_PATH}")
