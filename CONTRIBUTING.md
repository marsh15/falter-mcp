# Contributing to Falter

Use Python 3.12 or 3.13 and install the committed environment with `uv sync --locked`.
Keep changes focused on one observable behavior. Add a regression that distinguishes
the failure from a legitimate control, then run the relevant tests before expanding
the change. Commit messages should explain the change in plain English and describe
its reason when the subject alone is insufficient.

Before submitting a code change, run:

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv build
```

The end-to-end runs against the reference server are slow: one worker needs over 20 minutes for
the full suite. For a quick loop use `uv run --locked pytest -m "not reference" -n 4`. Before
you submit, run everything. This covers the same tests as plain `pytest`, using four workers except
for the container tests, which have time limits and run one at a time:

```sh
uv run --locked pytest -m "not docker" -n 4 --dist loadgroup
uv run --locked pytest -m docker
```

Tests that share a slow module fixture need the same `xdist_group` mark. It keeps them on one
worker, and on one CI host when `--shard K/N` splits a run. Useful focused suites include `compatibility`, `harness_safety`, `vertical_slice`,
`benchmark`, and `release_acceptance`. Linux and macOS CI must pass. The opt-in worker
test requires a separately approved disposable Linux worker; a local skip is not
evidence that worker controls passed. Do not enable paid execution or install and run
unfamiliar targets automatically.

## Adding a check

Identify the exact protocol requirement, reviewed contract, or explicit deployment
policy being evaluated. Define prerequisites and the evidence needed for a verdict.
A tool error, transport failure, SDK exception, or timeout is not by itself proof of
a server defect. Missing evidence must remain blocked, unsupported, inconclusive, or a
harness error, as appropriate. Required incomplete checks must never pass the gate.

Include a paired clean control and an independently activated defect. Where a check
needs a real SDK-built server, add the defect to `reference/` and its expected result
to `tests/test_reference_server.py`. Assert both the
check outcome and resulting CLI exit status. Verify finding attribution and fresh
replay. If the change affects artifacts, validate them against exported schemas and
check that sensitive values remain redacted. Keep malformed-target resilience tests
separate from the target-defect benchmark denominator.

## Adding a profile

Pin the target identity and explicitly list approved tools. Use fixture bindings and
synthetic values instead of permanent paths or real credentials. Seed known state and
declare independently observable postconditions. For a multi-call workflow, name each
call and predeclare its arguments; target responses must not authorize later calls.

Only assert guarantees the target actually promises. Repeated creation, different
retry acknowledgments, partial cancellation, and changing time-dependent data can all
be legitimate. Document the source of the selected contract. Test a clean control,
the intended defect, fixture reset between scenarios, and replay in fresh fixtures.

Controlled example profiles demonstrate harness behavior. Admitting a real upstream
target also requires its exact artifact, reviewed configuration, tool subset, fixture
seams, compatibility evidence, and an execution environment appropriate to its trust.
Do not run unfamiliar packages natively under the controller's credentials.

## Evidence and privacy

Keep run bundles under ignored private artifact directories. Review the contents before
sharing a bundle, rendered report, or workflow log. Hashes establish byte integrity;
they do not establish that an untrusted replay bundle is safe to execute.

Do not commit private planning material, research evidence, credentials, or unreviewed
findings. Upstream reports and publication require human review. See [SECURITY.md](SECURITY.md)
for private reporting guidance and [README.md](README.md) for supported capabilities.

## Publish a release

Update the version in pyproject.toml and src/falter/__init__.py, refresh uv.lock
and record the changes in CHANGELOG.md. Wait for main CI to pass on that commit.
Run the Release workflow from main once. It creates a GitHub release and attaches
the wheel, source archive and SHA256SUMS. Use a new version for changed files.

PyPI is opt-in. Before enabling it, configure a PyPI trusted publisher for
marsh15/falter-mcp, release.yml and the pypi environment. If only the upload
fails, rerun the failed job after correcting publisher settings.

To publish a version that is already on GitHub, run the workflow from main with only
its tag: `gh workflow run release.yml -f pypi_tag=v0.1.2`. It builds nothing and
creates no release. It downloads that release's files, checks them against SHA256SUMS
and uploads those same files. Releases without SHA256SUMS, such as v0.1.0, are refused.
