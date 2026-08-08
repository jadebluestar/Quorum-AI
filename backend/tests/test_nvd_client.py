import httpx
import pytest

from app.core.nvd_client import NVDClient

# Real network access to services.nvd.nist.gov is unreachable from this
# environment (confirmed — see TASKS.md W05 notes), so these tests drive
# NVDClient through httpx's MockTransport instead, the same approach used
# for GithubClient's tests when no live GitHub token/repo is available.
SAMPLE_RESPONSE = {
    "vulnerabilities": [
        {
            "cve": {
                "id": "CVE-2023-99999",
                "descriptions": [{"lang": "en", "value": "Example vulnerable deserialization in libfoo."}],
                "metrics": {
                    "cvssMetricV31": [{"cvssData": {"baseScore": 9.8, "baseSeverity": "CRITICAL"}}]
                },
                "weaknesses": [{"description": [{"lang": "en", "value": "CWE-502"}]}],
            }
        }
    ]
}


@pytest.mark.asyncio
async def test_lookup_cves_for_package_parses_response():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["keywordSearch"] == "libfoo"
        return httpx.Response(200, json=SAMPLE_RESPONSE)

    client = NVDClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://services.nvd.nist.gov/rest/json/cves/2.0")

    vulnerabilities = await client.lookup_cves_for_package("libfoo")

    assert len(vulnerabilities) == 1
    assert vulnerabilities[0]["cve"]["id"] == "CVE-2023-99999"
    await client.aclose()


@pytest.mark.asyncio
async def test_lookup_cves_for_package_degrades_to_empty_list_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = NVDClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://services.nvd.nist.gov/rest/json/cves/2.0")

    vulnerabilities = await client.lookup_cves_for_package("libfoo")

    assert vulnerabilities == []
    await client.aclose()


@pytest.mark.asyncio
async def test_lookup_cves_for_package_degrades_to_empty_list_on_network_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("simulated: no network in this environment")

    client = NVDClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://services.nvd.nist.gov/rest/json/cves/2.0")

    vulnerabilities = await client.lookup_cves_for_package("libfoo")

    assert vulnerabilities == []
    await client.aclose()


def test_api_key_sets_auth_header_when_provided():
    client = NVDClient(api_key="test-key-123")
    assert client._client.headers["apikey"] == "test-key-123"


def test_no_api_key_omits_auth_header():
    client = NVDClient(api_key="")
    assert "apikey" not in client._client.headers
