# Infragram read-only MCP adapter — local preview

This separately installable Python SDK adapter is not part of the production
runtime. It starts only on local stdio, and does not add routes, change
business logic or deploy a public MCP service. Use it with a trusted local
MCP client. A connected AI host may transmit tool outputs to its own model;
do not call the owner-only aggregate tool if that would violate your data
handling requirements.

## Tools

Only the two public status tools are advertised by default. The owner-only
aggregate tool is registered only after the operator explicitly enables
`INFRAGRAM_ENABLE_OWNER_COUNTS=1` in the trusted local process.

| Tool | Output | Access |
|---|---|---|
| `get_infrastructure_status` | Fixed API liveness label | No key |
| `get_service_readiness` | Readiness boolean, not diagnostic details | No key |
| `get_owned_resource_counts` | Account and operation record totals for the key's owner | Separate opt-in and personal read-only key |

Counts are not evidence of execution success or capacity. No customer data,
account identifiers, messages, operation arguments, errors or CRM counts are
returned. There is no write tool or generic request tool. This subset is
intentional: other client API responses cannot be assumed safe for model use.

The adapter calls the existing public liveness/readiness routes. The
owner-count tool first checks the existing personal key's scope through the
native authenticated API (without returning its identity data), then calls
the existing read-only owner summary on native MCP. Requests are bounded,
never followed across redirects, and sent only to the verified HTTPS origin
`https://infragram.up.railway.app`. The adapter does not invent an API-key
scheme or depend on Mini App sessions.

Static resource `infragram://public/health-contract` provides neutral public status
contract text without an upstream call. No prompt templates or remote shared
network transport are installed.

## Install and test locally

Python 3.12 or later. Tested with the official MCP Python SDK 1.29.0, HTTPX
0.28.1 and Pydantic 2.13.4. Direct dependencies are pinned independently of
Infragram's production requirements. No additional hosting or paid service
is required.

```sh
cd mcp-server
python -m venv .venv
# Activate the virtual environment for your OS.
python -m pip install .
python -m unittest discover -s tests -v
```

The tests use mocked upstream HTTP and the real MCP SDK's client/server
protocol. Production user keys are neither needed nor used in tests.

## Connect a trusted local client

For status-only access no key is required. In Claude Desktop or Cursor's
documented local MCP configuration, add a stdio server and replace the
command placeholder with the absolute path of the installed executable.
Use the appropriate path under the virtual environment (for example
`.venv/bin/infragram-mcp` on POSIX or
`.venv\\Scripts\\infragram-mcp.exe` on Windows).

```json
{
  "mcpServers": {
    "infragram-readonly": {
      "command": "<ABSOLUTE_PATH_TO_INFRAGRAM_MCP_EXECUTABLE>",
      "env": {
        "INFRAGRAM_API_URL": "https://infragram.up.railway.app"
      }
    }
  }
}
```

Verify the default client lists exactly the two public status tools. Invoke a public
liveness tool only when its result is useful.

**Optional owner-only tool:** if you want the adapter to read your own
aggregate counts, create a new personal API key with only the **read** scope
in Infragram Mini App → Integrations. Choose a trusted local client and explicitly opt in by setting
`INFRAGRAM_ENABLE_OWNER_COUNTS=1`. This is required in addition to the
key; setting a key alone does not enable owner access. Supply that key to
the local process as `INFRAGRAM_API_KEY`, using your trusted client's
documented local secret mechanism. Do not use an administrator credential,
write-scoped key, bot token, or Telegram session. The server refuses
missing/incorrect-format keys and refuses any authenticated scope other
than exclusively read. Existing API keys can have wider read abilities
outside this adapter. Aggregate account/operation counts may themselves be
business-sensitive; only enable the third tool if the client and any model
handling the result are approved for this data. Never put real keys into prompts, public configuration,
repository files, third-party hosted connectors or logs. Revoke the key when
no longer needed. Do not assume environment-variable substitution works in
a client unless its documentation confirms it.

The existing native authenticated MCP and other REST interfaces are not
generic passthroughs in this adapter. It is not an OAuth application, a
published plugin, or a ChatGPT Store listing. The public OpenAPI file is a
separate, minimal liveness contract that requires no key; it does not
describe the local owner-only capability. From the repository root run
`python scripts/export_ai_openapi.py --check` to verify the source-derived
allowlist without importing the production application. If a reviewed
handler changes, export fails until the change is reviewed and the exporter
updated. No internal route catalog is exported.

## Verification boundaries

The local tool contract is tested with synthetic responses. Authenticated
production calls, external AI-host handling, application-store acceptance
and public plugin deployment are not verified. Use the upstream application
for owner-authorized management. Prefer a narrowly scoped dedicated
aggregate-only production credential in a future design if a remote-hosted
connector is required; do not give a broad personal key to an external host.

Official SDK: <https://github.com/modelcontextprotocol/python-sdk>.
