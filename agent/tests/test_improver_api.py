"""Safe error parsing for the improver's backend client."""

import httpx
import pytest

from agent.api import BackendError
from agent.improver_api import ImproverApi


@pytest.mark.parametrize(
    ("status_code", "content", "headers", "body_description"),
    [
        (
            404,
            b'{"detail":"sensitive customer content"}',
            {"content-type": "application/json"},
            "JSON error detail",
        ),
        (
            502,
            b'{"error":"upstream unavailable"}',
            {"content-type": "application/json"},
            "JSON body without a string detail",
        ),
        (503, b"gateway unavailable", {"content-type": "text/plain"}, "non-JSON"),
    ],
)
def test_backend_errors_keep_status_and_safe_response_context(
    status_code: int,
    content: bytes,
    headers: dict[str, str],
    body_description: str,
) -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, content=content, headers=headers)

    with (
        httpx.Client(
            transport=httpx.MockTransport(respond), base_url="http://backend"
        ) as client,
        pytest.raises(BackendError) as raised,
    ):
        ImproverApi(client).get_round("ROUND-1")

    assert raised.value.status_code == status_code
    assert "GET /api/improvement/rounds/ROUND-1" in raised.value.detail
    assert f"HTTP {status_code}" in raised.value.detail
    assert body_description in raised.value.detail
    assert "sensitive customer content" not in str(raised.value)


def test_conflict_still_verifies_owned_work_before_reporting_error() -> None:
    verified: list[bool] = []

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "lease secret"})

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://backend"
    ) as client:
        api = ImproverApi(client, verify_work=lambda: verified.append(True))
        with pytest.raises(BackendError) as raised:
            api.get_round("ROUND-1")

    assert verified == [True]
    assert raised.value.status_code == 409
    assert "lease secret" not in str(raised.value)
