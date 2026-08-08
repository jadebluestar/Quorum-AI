import logging

import httpx

from app.core.config import settings

logger = logging.getLogger("quorum.nvd")

NVD_API_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"


class NVDClient:
    """Thin async wrapper around the NVD CVE 2.0 API: given a package name
    newly imported in a diff (see app/services/import_extractor.py), look up
    known CVEs mentioning it.

    Network access to services.nvd.nist.gov is unreachable from this
    development environment (confirmed — see TASKS.md W05 notes), so this
    client's real HTTP behavior is only exercised via a stubbed transport in
    tests/test_nvd_client.py, the same pattern used for GithubClient in
    Weekend 1-3's tests.

    Simplification: NVD's `keywordSearch` matches free text across a CVE's
    description, not a structured package/version lookup (that requires a
    curated CPE dictionary, out of scope here) — so results are a best-effort
    signal, not a precise version-matched vulnerability list.
    """

    def __init__(self, api_key: str | None = None, timeout: float = 10.0):
        self.api_key = api_key or settings.nvd_api_key
        headers = {"apiKey": self.api_key} if self.api_key else {}
        self._client = httpx.AsyncClient(base_url=NVD_API_URL, headers=headers, timeout=timeout)

    async def lookup_cves_for_package(self, package_name: str, results_per_page: int = 5) -> list[dict]:
        try:
            response = await self._client.get("", params={"keywordSearch": package_name, "resultsPerPage": results_per_page})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("NVD lookup failed, skipping", extra={"package": package_name, "error": str(exc)})
            return []
        return response.json().get("vulnerabilities", [])

    async def aclose(self) -> None:
        await self._client.aclose()
