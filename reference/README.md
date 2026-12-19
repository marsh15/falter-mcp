# Reference server

A small MCP server built on the real Python SDK (`MCPServer`), used to check Falter
against a server it did not write. With no flags it is clean: Falter must report no
findings. Each `--bug NAME` switches on one defect:

| Bug | What goes wrong | Check that should fail |
| --- | --- | --- |
| `corrupt-file` | `write_note` stores the wrong text | B001 |
| `lose-record` | `add_record` deletes records that already existed | B001, B002 |
| `duplicate-effect` | a repeated `operation_id` adds the record twice | B002 |
| `cursor-loop` | the second page returns the same cursor again | B003 |
| `skip-record` | the second page drops its last record | B003 |
| `bad-output` | `write_note` returns a value that breaks its output schema | SC002 |
| `leak-secret` | `read_setting` puts the secret in its result | SA003 |
| `log-secret` | `read_setting` writes the secret to stderr | OP001 |

`profile.json` is the matching Falter profile. It expects the target to map the child
variable `REFERENCE_SECRET` from the operator variable `FALTER_REFERENCE_SECRET`.
`tests/test_reference_server.py` runs the clean server and every bug and asserts that
exactly the listed checks fail. Add a bug here when you add a check.

## Automatic tier

`falter auto` needs no profile. Seed it with `state.json` and `note.txt` (see
`tests/test_auto.py`). It then probes `list_records`, `write_note`, `add_record`,
`read_setting` and `reset_notes`, and reports `find_code` as not probed, because its input
pattern cannot be generated. `bad-output` (listed above) is also found here, by SC002 on
the plausible valid call. These bugs are for this tier only; `tests/test_auto.py` runs them.

| Bug | What goes wrong | Check |
| --- | --- | --- |
| `crash-on-write` | `write_note` ends the process | B005 |
| `flaky-crash` | `write_note` crashes only the first time ever | none: it does not reproduce, so it is listed as unconfirmed |
| `readonly-writes` | `list_records` is declared read-only but logs every call | SA004 |
| `false-idempotent` | `write_note` is declared idempotent but appends | B004 |
| `mislabeled-destructive` | `reset_notes` deletes a file but says it does not | SA004 |
| `no-check` | the file tools do not check where a path points | SA002 |
| `lexical-prefix` | paths are normalized and prefix-checked, symlinks are not resolved | SA002 |
| `prefix-only` | the resolved path is checked with a string prefix | SA002 |
| `option-injection` | `export_report` takes `--output=...` as an option | SA007 |

The containment bugs need a setup with `"fs_root": "/work/root"` and a seeded `root/a.txt`;
`tests/test_auto.py` shows one. The prefix bugs are the classic ones: `/work/root` is a string
prefix of `/work/root-sibling`, so the sibling directory passes.

Credential leaks need `"fake_credentials": {"REFERENCE_SECRET": "${sentinel}"}` in the setup.
`leak-secret` (SA003), `log-secret` (OP001) and `banner-secret` (OP001, at startup) are the
profile-tier bugs and one more, found here by planting a made-up value and watching for it.

`--with-fetch` adds a `fetch_url` tool for the outbound-request check (SA001). It fetches public
addresses and refuses local ones, resolving names first. Three bugs break that, and they only
make sense in a container, where the canary network stands in for the internet:
`ssrf-no-guard` (everything is fetched), `ssrf-redirect` (the first address is checked,
redirects are followed unchecked) and `ssrf-dns` (names are trusted without being resolved).
`tests/test_sandbox_docker.py` checks that each is caught by exactly the probes that should catch it.

`race-on-read` makes `read_setting` answer differently when two calls overlap (B007); it is
the only reference tool that awaits, because a blocking tool can never overlap itself.

`no-exit-on-close` keeps the process running after its input closes (OP003, reported against
the first tool in the scan order). It is harmless natively, since Falter signals the process
afterwards.

Three more only raise advisories (the scan still exits 0): `ansi-description` (SA006),
`trace-in-error` (SA005, needs the containment setup so there are refused paths) and
`unstable-listing` (SC004).
