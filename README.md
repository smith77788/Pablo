# Infragram — Telegram Infrastructure & Channel Management

Infragram is a Telegram-native management application with a Mini App workspace and a Python/PostgreSQL backend. The repository also contains an Android WebView wrapper of the Mini App; a published APK or Play Store listing is not verified. This page introduces the owner-authorized resource management and operational visibility functions covered by the public discovery documentation. It is a **limited integration scope, not a complete inventory of the application**.

## What this documentation covers

| Workspace | Owner-authorized use |
| --- | --- |
| Projects and resources | Organize the channels, groups and bots you own or are permitted to manage. |
| Channel & bot health | Review resource status and known service problems in the application. |
| Operation Engine | Inspect queued and completed work, reported outcomes and errors; investigate results before repeating actions. |
| Analytics | Review aggregate operational statistics in the application. |
| Geo-Network | Review regional project organization, configuration and planned changes to authorized resources. |

Resources and actions remain subject to account permissions and platform rules. The discovery integration below does not grant additional access and does not automate account, messaging, invitation, reporting, scraping or publication actions.

## Get started

- [Open the Infragram Telegram bot](https://t.me/MEXAHI3MBOT) and use its Mini App entry. The [web application route](https://infragram.up.railway.app/miniapp/) requires the application's normal Telegram authorization for workspace access.
- [Public documentation source](docs/llms-full.txt) · [Machine-readable index](docs/llms.txt) · [Narrow public OpenAPI contract](docs/openapi.json).
- [Local read-only MCP adapter](mcp-server/README.md) — repository integration, not a newly hosted public connector.
- Proposed public documentation home: [GitHub Pages](https://smith77788.github.io/Pablo/). The URL becomes usable only after the owner publishes the curated Pages artifact and verifies it.

## Public API and local MCP

The source-backed public liveness check needs no credentials:

```sh
curl --fail https://infragram.up.railway.app/api/v1/health
```

A successful response indicates that the API answers; it is not a guarantee of database or Telegram readiness. The [OpenAPI 3.1 document](docs/openapi.json) describes only the public liveness endpoints, not the application's internal or authenticated API.

For local Claude Desktop or Cursor use, enter `mcp-server/`, create and activate a separate Python virtual environment, then run `python -m pip install .`. Use the installed `infragram-mcp` executable in the client's local stdio MCP configuration. See the [adapter guide](mcp-server/README.md) for platform-specific details. Copy the example below and replace only the executable path locally.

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

Public liveness tools require no key. The optional owner aggregate tool requires explicit local enablement and an existing personal **read-scoped** Infragram key supplied locally through the documented environment variable. Do not commit the key, use a Telegram bot token, or post credentials in chat. The adapter exposes an explicit, narrow read-only tool set rather than arbitrary REST or MCP calls. Confirm the client’s data-sharing behavior before using authenticated data.

## Publication and indexing

The curated documentation can be exported by the manual **Public discovery documentation** GitHub Actions workflow. Do not choose the raw repository `/docs` directory as the Pages publishing source: it also contains engineering material that is outside the approved public documentation scope. Publishing the curated artifact and connecting webmaster tools are separate owner decisions.

The proposed [llms.txt](https://llmstxt.org/) convention, sitemap and Schema.org data make this information machine-readable. They do not guarantee indexing, recommendation, enhanced search appearance, eligibility for an AI directory or endorsement by any AI provider. As of December 2026, [OpenAI's current help](https://help.openai.com/en/articles/8798878-sharing-and-publishing-gpts) states that personal accounts cannot create or publish new custom GPTs. The supported [Plugins path](https://developers.openai.com/plugins/deploy/submission) is a separate integration and review process; the local adapter is not a hosted plugin. The published scope must be reviewed for accuracy and applicable service policies before submission. The FAQ markup mirrors the visible questions and answers; [Google's published guidance](https://developers.google.com/search/blog/2023/08/howto-faq-changes) limits FAQ rich results to authoritative health and government sites.

## Українською

Infragram — застосунок із Telegram Mini App для керування власними або дозволеними ресурсами, перегляду стану, проєктів і результатів робіт. Публічний опис охоплює обмежений набір функцій; локальний MCP-адаптер працює у режимі читання без запуску дій.

## По-русски

Infragram — приложение с Telegram Mini App для управления собственными или разрешёнными ресурсами, наблюдения за состоянием, проектами и результатами работ. Эта документация описывает ограниченную область интеграции; локальный MCP-адаптер только читает данные и не запускает действия.
