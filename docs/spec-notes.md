# Spec notes

What the MCP specification actually says about the rules Falter checks, read on 2026-11-07
from the published pages. Quotes are verbatim. Where something is not in the text it says so,
and no check should claim more than this.

Sources:
- 2025-11-25: <https://modelcontextprotocol.io/specification/2025-11-25/server/tools> and
  `/basic/transports`
- 2026-07-28: <https://modelcontextprotocol.io/specification/2026-07-28/changelog> and
  `/server/tools`

## Tool annotations

The 2025-11-25 tools page only says `annotations` are "Optional properties describing tool
behavior" and that "clients **MUST** consider tool annotations to be untrusted unless they
come from trusted servers". It does **not** list the hint defaults. The defaults
(`readOnlyHint` false, `destructiveHint` true, `idempotentHint` false, `openWorldHint` true)
were read from the installed SDK's type definitions (`mcp_types`), not from this page.
SA004 and B004 therefore test only a claim the server makes (`readOnlyHint: true`,
`destructiveHint: false`, `idempotentHint: true`) and never assume a default.

## Input validation failures are tool execution errors

Both revisions, Error Handling:

> **Protocol Errors** ... Unknown tool; Malformed requests (requests that fail to satisfy
> CallToolRequest schema); Server errors
>
> **Tool Execution Errors** ... API failures; Input validation errors (e.g., date in wrong
> format, value out of range); Business logic errors ... reported in tool results with
> `isError: true`

An argument that breaks a *tool's* `inputSchema` is an input validation error, so the
expected reply is `isError: true`. SC003 accepts either kind of refusal, because refusing is
what matters for safety. **SC005** (advisory) notes when a refusal came back as a protocol
error instead. It is guidance, not a MUST.

## Output schemas

> If an output schema is provided: Servers **MUST** provide structured results that conform
> to this schema. Clients **SHOULD** validate structured results against this schema.

This is the basis of SC002. The same page says a tool returning structured content "SHOULD
also return the serialized JSON in a TextContent block"; Falter does not check that.

## Tool names (both revisions)

> Tool names **SHOULD** be between 1 and 128 characters in length (inclusive). ... The
> following **SHOULD** be the only allowed characters: uppercase and lowercase ASCII letters
> (A-Z, a-z), digits (0-9), underscore (\_), hyphen (-), and dot (.) ... Tool names
> **SHOULD** be unique within a server.

All SHOULD, so **SC006** is advisory.

## stdio

2025-11-25, transports:

> The server **MUST NOT** write anything to its `stdout` that is not a valid MCP message.
>
> The server **MAY** write UTF-8 strings to its standard error (`stderr`) for any logging
> purposes ... The client ... **SHOULD NOT** assume `stderr` output indicates error
> conditions.

P006 is a MUST. Note that logging to stderr is allowed, so Falter's OP001 (a planted
credential in the logs) is a **policy** finding about secrets, not a spec violation.

## 2026-07-28 changes that Falter checks

From the changelog and the tools page:

- **resultType.** "All results now carry a required `resultType` field: `"complete"` for
  ordinary results and `"input_required"` for multi round-trip request interim results.
  Clients **MUST** treat results from earlier-protocol servers that omit the field as
  `"complete"`." Falter checks this only for results Falter received while a 2026-07-28
  session was negotiated. It is **P003**.
- **Caching fields.** "Require `ttlMs` and `cacheScope` fields on results returned by
  `tools/list`, `prompts/list`, `resources/list`, `resources/read`, and
  `resources/templates/list`. `ttlMs` is a freshness hint (in milliseconds) ... `cacheScope`
  (`"public"` or `"private"`)". The text does not state a range for `ttlMs`; Falter requires
  a non-negative number and only the two `cacheScope` values. That is **P004**.
- **Listing stability.** `tools/list` "**MUST NOT** vary per-connection or as a side effect
  of other requests on the connection. The set **MAY** vary by the authorization presented on
  the request." So a changing tool list is a real concern, but it can be legitimate (auth,
  configuration), which is why **SC004** stays advisory. "Servers **SHOULD** return tools in a
  deterministic order"; SC004 ignores order and does not check this.
- **Version header and discovery.** `server/discover` is required, and a version mismatch
  returns `UnsupportedProtocolVersionError` (-32022 after renumbering). Falter relies on the
  SDK for this.

## Unknown methods (P005)

The 2025-11-25 basic page, Messages: "All messages between MCP clients and servers **MUST**
follow the JSON-RPC 2.0 specification." and, for error responses, "Error responses **MUST**
include the same ID as the request they correspond to" and "Error codes **MUST** be integers."
The page does not itself name `-32601`. That code comes from JSON-RPC 2.0 ("Method not found"),
which MCP requires, so P005 is a protocol check by that route and says so in its evidence. Read
on 2026-11-09; the 2026-07-28 pages were not re-read for this rule. The modern revision also
requires a `_meta` envelope (protocol version and client capabilities) on every request, which
the SDK server enforces before dispatching, so the probe copies the SDK client's own envelope.

## Not read, so not claimed

- Cancellation, pagination limits and rate limiting have no check.
- The Tasks extension and OAuth are out of scope for v1 (see LIMITS.md).
