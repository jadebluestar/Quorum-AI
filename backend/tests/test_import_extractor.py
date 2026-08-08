from app.services.import_extractor import extract_new_imports

PY_PATCH = """@@ -1,3 +1,5 @@
+import requests
+from cryptography.fernet import Fernet
 import os
 from . import local_helper
 def f():
"""

JS_PATCH = """@@ -1,2 +1,4 @@
+import axios from 'axios';
+const lodash = require('lodash');
 import './local-module';
 function f() {}
"""


def test_extracts_python_import_and_from_import():
    packages = extract_new_imports(PY_PATCH)

    assert "requests" in packages
    assert "cryptography" in packages


def test_ignores_unchanged_and_relative_python_imports():
    packages = extract_new_imports(PY_PATCH)

    assert "os" not in packages  # context line, not added
    assert "local_helper" not in packages  # relative import


def test_extracts_js_import_and_require():
    packages = extract_new_imports(JS_PATCH)

    assert "axios" in packages
    assert "lodash" in packages
    assert "local-module" not in packages


def test_no_imports_returns_empty_list():
    assert extract_new_imports("@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n") == []


def test_deduplicates_repeated_imports():
    patch = "@@ -1,2 +1,3 @@\n+import requests\n+import requests\n def f():\n"
    assert extract_new_imports(patch) == ["requests"]


# --- Standard-library/core modules never reach the NVD lookup -------------
# NVD's CVE lookup (app/core/nvd_client.py) is a free-text keyword search,
# not version-matched — searching for a common short stdlib name like "os"
# or "ssl" returns huge numbers of unrelated CVEs that merely mention that
# word, not real vulnerabilities. Found via a real PR importing
# smtplib/ssl/email/os; see ARCHITECTURE.md §5p.


def test_python_stdlib_imports_are_excluded():
    patch = "@@ -1,4 +1,8 @@\n+import os\n+import ssl\n+import smtplib\n+from email.mime.text import MIMEText\n def f():\n"
    packages = extract_new_imports(patch)

    assert packages == []


def test_python_stdlib_and_third_party_imports_mixed():
    patch = "@@ -1,2 +1,4 @@\n+import os\n+import requests\n def f():\n"
    assert extract_new_imports(patch) == ["requests"]


def test_node_core_modules_are_excluded():
    patch = "@@ -1,3 +1,5 @@\n+const fs = require('fs');\n+const path = require('path');\n function f() {}\n"
    assert extract_new_imports(patch) == []


def test_node_core_and_third_party_modules_mixed():
    patch = "@@ -1,2 +1,4 @@\n+const fs = require('fs');\n+import axios from 'axios';\n function f() {}\n"
    assert extract_new_imports(patch) == ["axios"]
