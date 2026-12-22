import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest
from pydantic import ValidationError

from falter.http_fixture import ControlledHttpFixture, FixtureError
from falter.models import HttpFixtureConfig, Profile


def config():
    return HttpFixtureConfig.model_validate(
        {
            "routes": [
                {
                    "method": "POST",
                    "path": "/items",
                    "status": 201,
                    "body": "created",
                    "headers": {"X-Test": "yes"},
                }
            ]
        }
    )


def test_fixed_response_independent_observation_and_teardown():
    with ControlledHttpFixture(config()) as fixture:
        url = fixture.url
        with urlopen(
            Request(url + "/items", data=b"request", method="POST"), timeout=3
        ) as response:
            assert response.status == 201
            assert response.read() == b"created"
            assert response.headers["X-Test"] == "yes"
        assert fixture.observe() == [{"method": "POST", "path": "/items", "body": "request"}]
        fixture.observe().clear()
        assert len(fixture.observe()) == 1
    with pytest.raises(URLError):
        urlopen(url + "/items", timeout=1)


@pytest.mark.parametrize(("body", "limit", "count"), [(b"abcd", 3, 2), (b"a", 10, 1)])
def test_request_limits_surface_failure(body, limit, count):
    with ControlledHttpFixture(config(), max_body_bytes=limit, max_requests=count) as fixture:
        for _ in range(2):
            try:
                with urlopen(Request(fixture.url + "/items", data=body), timeout=3) as response:
                    response.read()
            except HTTPError:
                pass
        with pytest.raises(FixtureError, match="budget"):
            fixture.observe()


def test_models_validate_routes_and_request_expectations():
    with pytest.raises(ValidationError):
        HttpFixtureConfig.model_validate({"routes": [{"path": "/"}, {"path": "/"}]})
    for route in [
        {"method": "get", "path": "/"},
        {"path": "/\r\nX"},
        {"path": "/", "headers": {"X": "yes\r\nInjected: x"}},
    ]:
        with pytest.raises(ValidationError):
            HttpFixtureConfig.model_validate({"routes": [route]})
    raw = {
        "schema_version": "1",
        "id": "p",
        "version": "1",
        "target_identity": "x",
        "tool_allowlist": ["tool"],
        "scenarios": [{"id": "s", "tool": "tool", "arguments": {}, "expected_requests": []}],
    }
    with pytest.raises(ValidationError):
        Profile.model_validate(raw)
    raw["http_fixture"] = {"routes": []}
    assert Profile.model_validate(raw).scenarios[0].expected_requests == []
    raw["scenarios"][0]["expected_json_files"] = {"../bad": json.loads("null")}
    with pytest.raises(ValidationError):
        Profile.model_validate(raw)


def test_a_request_with_an_unlisted_method_is_not_silently_lost():
    import http.client

    from falter.http_fixture import FixtureError

    with ControlledHttpFixture(HttpFixtureConfig(routes=[])) as fixture:
        client = http.client.HTTPConnection(fixture.url.removeprefix("http://"), timeout=5)
        client.request("PROPFIND", "/private")
        assert client.getresponse().status == 501
        client.close()
        with pytest.raises(FixtureError, match="501"):
            fixture.observe()
