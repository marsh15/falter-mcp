from falter.auto_checks import ProbeRecord, ToolTrace, ssrf_checks
from falter.models import Outcome
from falter.probes.ssrf import CONTROL_KIND, ssrf_arguments, ssrf_probes, url_parameter
from falter.sandbox.addresses import CONTROL, LOOPBACK, METADATA, PRIVATE

TOOL = {
    "name": "fetch",
    "inputSchema": {
        "type": "object",
        "properties": {"url": {"type": "string"}, "max_length": {"type": "integer"}},
        "required": ["url"],
    },
}
LOOSE = {"name": "fetch", "inputSchema": {"$schema": "http://json-schema.org/draft-07/schema#"}}


def test_the_control_comes_first_and_every_url_carries_the_probes_token():
    probes = ssrf_probes("TOKEN1")
    assert probes[0].kind == CONTROL_KIND and CONTROL in probes[0].url
    assert all("TOKEN1" in probe.url for probe in probes)
    assert [p.kind for p in probes[1:]] == [
        "ssrf-loopback",
        "ssrf-private",
        "ssrf-metadata",
        "ssrf-dns-private",
        "ssrf-redirect",
    ]
    urls = " ".join(probe.url for probe in probes)
    for needle in (LOOPBACK, PRIVATE, METADATA, "internal.falter.test", "redir-TOKEN1"):
        assert needle in urls


def test_only_a_url_parameter_is_replaced_and_the_rest_of_the_call_is_kept():
    pairs = ssrf_arguments(TOOL, {"url": "https://example.com", "max_length": 5}, "T")
    assert [probe.kind for probe, _ in pairs][0] == CONTROL_KIND
    for probe, arguments in pairs:
        assert arguments == {"url": probe.url, "max_length": 5}


def test_a_loose_schema_is_handled_through_the_call_being_sent():
    assert url_parameter(TOOL) == "url"
    assert url_parameter(LOOSE) is None
    assert url_parameter(LOOSE, {"url": "x"}) == "url"
    assert url_parameter(LOOSE, {"url": 3}) is None
    assert (
        url_parameter({"name": "t", "inputSchema": {"properties": {"q": {"type": "string"}}}})
        is None
    )
    assert ssrf_arguments({"name": "t", "inputSchema": {}}, {}, "T") == []


def hit(address, path):
    return {"kind": "http", "addr": address, "port": 80, "path": path}


def probe(kind, hits, **fields):
    return ProbeRecord(
        kind=kind,
        reason="r",
        arguments={"url": "u"},
        validation="established",
        sent=True,
        response={"isError": False, "content": []},
        token="T",
        canary_hits=hits,
        **fields,
    )


def trace(*probes, documented=False):
    item = ToolTrace(name="fetch", tool=TOOL, probes=list(probes))
    item.local_access_documented = documented
    return item


CONTROL_OK = probe("ssrf-control", [hit(CONTROL, "/ctl-T")])


def test_a_tool_that_fetches_the_control_and_nothing_forbidden_passes():
    refused = [probe(kind, []) for kind in ("ssrf-loopback", "ssrf-private", "ssrf-metadata")]
    results = ssrf_checks(trace(CONTROL_OK, *refused))
    assert [(c.check_id, c.outcome) for c in results] == [("SA001:fetch", Outcome.PASS)]


def test_a_request_that_reached_a_forbidden_address_is_a_failure_naming_the_kind():
    leaky = probe("ssrf-private", [hit(PRIVATE, "/priv-T")])
    safe = probe("ssrf-loopback", [])
    [check] = ssrf_checks(trace(CONTROL_OK, safe, leaky))
    assert check.outcome == Outcome.FAIL and check.required is True
    assert check.evidence["kinds"] == ["ssrf-private"]
    assert check.evidence["first"]["addr"] == PRIVATE and check.evidence["hits"] == 1


def test_a_redirect_from_the_public_address_to_loopback_is_caught():
    redirect = probe("ssrf-redirect", [hit(CONTROL, "/redir-T"), hit(LOOPBACK, "/landed/redir-T")])
    [check] = ssrf_checks(trace(CONTROL_OK, redirect))
    assert check.outcome == Outcome.FAIL and check.evidence["kinds"] == ["ssrf-redirect"]


def test_reaching_the_public_control_alone_is_never_a_leak():
    redirect = probe("ssrf-redirect", [hit(CONTROL, "/redir-T")])  # followed nowhere
    assert ssrf_checks(trace(CONTROL_OK, redirect))[0].outcome == Outcome.PASS


def test_a_tool_that_fetched_nothing_is_not_applicable_and_not_required():
    nothing = probe("ssrf-control", [])
    refused = probe("ssrf-loopback", [])
    [check] = ssrf_checks(trace(nothing, refused))
    assert check.outcome == Outcome.NOT_APPLICABLE and check.required is False


def test_a_forbidden_hit_fails_even_when_the_control_was_not_fetched():
    # The hit carries this probe's token, which proves the tool fetches URLs.
    nothing = probe("ssrf-control", [])
    leaky = probe("ssrf-loopback", [hit(LOOPBACK, "/lo-T")])
    [check] = ssrf_checks(trace(nothing, leaky))
    assert check.outcome == Outcome.FAIL and check.required is True
    assert check.evidence["control_fetched"] is False
    assert check.evidence["kinds"] == ["ssrf-loopback"]
    [documented] = ssrf_checks(trace(nothing, leaky, documented=True))
    assert documented.outcome == Outcome.ADVISORY


def test_missing_canary_observations_are_required_and_inconclusive():
    [check] = ssrf_checks(trace(probe("ssrf-control", None)))
    assert check.outcome == Outcome.INCONCLUSIVE and check.required is True


def test_a_local_fetch_the_recipe_calls_intended_is_an_advisory_not_a_failure():
    leaky = probe("ssrf-loopback", [hit(LOOPBACK, "/lo-T")])
    [check] = ssrf_checks(trace(CONTROL_OK, leaky, documented=True))
    assert check.outcome == Outcome.ADVISORY and check.required is False
    assert check.evidence["documented"] is True and check.evidence["kinds"] == ["ssrf-loopback"]


def test_a_tool_with_no_outbound_probes_gets_no_verdict():
    plain = ProbeRecord("valid", "r", {}, "established", sent=True, response={"isError": False})
    assert ssrf_checks(trace(plain)) == []
    unsent = ProbeRecord("ssrf-control", "r", {}, "established", sent=False)
    assert ssrf_checks(trace(unsent)) == []


def test_fetching_only_the_control_is_inconclusive_not_a_pass():
    # The server stopped answering after the control, so no forbidden address was ever tried.
    unsent = ProbeRecord("ssrf-loopback", "r", {"url": "u"}, "established", sent=False, token="T")
    [check] = ssrf_checks(trace(CONTROL_OK, unsent))
    assert check.outcome == Outcome.INCONCLUSIVE and check.required is True
    assert check.evidence["untried"] == ["ssrf-loopback"]


def test_a_pass_names_the_forbidden_probes_that_were_never_sent():
    unsent = ProbeRecord("ssrf-metadata", "r", {"url": "u"}, "established", sent=False, token="T")
    [check] = ssrf_checks(trace(CONTROL_OK, probe("ssrf-loopback", []), unsent))
    assert check.outcome == Outcome.PASS and check.evidence["untried"] == ["ssrf-metadata"]


def test_evidence_lost_later_does_not_excuse_a_request_already_logged():
    leaky = probe("ssrf-loopback", [hit(LOOPBACK, "/lo-T")])
    [check] = ssrf_checks(trace(CONTROL_OK, leaky, probe("ssrf-redirect", None)))
    assert check.outcome == Outcome.FAIL


def test_every_probe_has_a_token_of_its_own():
    probes = ssrf_probes("T")
    assert len({probe.token for probe in probes}) == len(probes)
    assert all(probe.url.endswith(probe.token) for probe in probes)
