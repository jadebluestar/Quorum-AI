import sys
import re

_PY_IMPORT = re.compile(r"^\s*(?:import\s+([\w.]+)|from\s+([\w.]+)\s+import)")
_JS_IMPORT_STATEMENT = re.compile(r"""^\s*import\s+(?:.*?\sfrom\s+)?['"]([^'"]+)['"]""")
_JS_REQUIRE_CALL = re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")

# sys.stdlib_module_names (Python 3.10+) is the runtime's own authoritative
# list — always correct for the interpreter actually running this, no
# hand-maintained list to go stale.
_PYTHON_STDLIB_MODULES = set(sys.stdlib_module_names)

# Node has no equivalent runtime-introspectable constant; this is Node's own
# documented core module list (https://nodejs.org/api/modules.html#core-modules),
# which changes rarely enough that a static set is a reasonable trade-off.
_NODE_CORE_MODULES = {
    "assert", "buffer", "child_process", "cluster", "console", "constants",
    "crypto", "dgram", "diagnostics_channel", "dns", "domain", "events",
    "fs", "http", "http2", "https", "inspector", "module", "net", "os",
    "path", "perf_hooks", "process", "punycode", "querystring", "readline",
    "repl", "stream", "string_decoder", "sys", "timers", "tls",
    "trace_events", "tty", "url", "util", "v8", "vm", "worker_threads", "zlib",
}


def extract_new_imports(patch_text: str) -> list[str]:
    """Best-effort top-level *third-party* package names newly introduced by
    a diff chunk (added lines only), used to drive the NVD CVE lookup — e.g.
    "requests.auth" or "from requests import x" both resolve to "requests".
    Relative imports (JS "./foo", Python leading-dot modules) are skipped:
    they're local files, not third-party packages with a CVE history to
    look up.

    Standard-library/core modules (Python's `os`/`ssl`/`smtplib`/..., Node's
    `fs`/`path`/...) are also skipped — NVD's CVE lookup
    (app/core/nvd_client.py) is a free-text keyword search, not a
    version-matched vulnerability database, so searching for a common short
    stdlib name like "os" or "ssl" returns huge numbers of unrelated CVEs
    that merely mention that word in their description, not anything about
    an actual vulnerability in that module. Found via a real PR run
    importing `smtplib`/`ssl`/`email`/`os` that produced a wall of
    irrelevant 1990s-era CVEs — see ARCHITECTURE.md §5p.
    """
    packages: list[str] = []

    for line in patch_text.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        added = line[1:]

        py_match = _PY_IMPORT.match(added)
        if py_match:
            module = py_match.group(1) or py_match.group(2)
            if module and not module.startswith("."):
                top_level = module.split(".")[0]
                if top_level not in _PYTHON_STDLIB_MODULES:
                    packages.append(top_level)
            continue

        # `require(...)` can appear anywhere in the statement (e.g. `const x
        # = require('y')`), so it's searched for rather than anchored like
        # the other two patterns which must start the (trimmed) line.
        js_match = _JS_IMPORT_STATEMENT.match(added) or _JS_REQUIRE_CALL.search(added)
        if js_match:
            module = js_match.group(1)
            if module and not module.startswith("."):
                top_level = module.split("/")[0]
                if top_level not in _NODE_CORE_MODULES:
                    packages.append(top_level)

    return list(dict.fromkeys(packages))
