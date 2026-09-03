# Design

## 1. Overview

This document specifies **how** the requirements in [requirements.md](requirements.md) are met. The
product rationale behind these choices is stated in [vision.md](vision.md).

Five ingestion outputs are embedded into a local Qdrant store and served by a patched NLWeb instance
that adds two Azure-specific tools.

| Site | Item type | Source | Answers |
|---|---|---|---|
| `azure-resources` | `Service` | ARG `resources` + `resourcecontainers` | What exists in my subscription |
| `azure-advisor` | `Recommendation` | ARG `advisorresources` | What should I improve |
| `azure-security` | `Report` | ARG `securityresources` | What is unresolved in my security posture |
| `azure-changes` | `Event` | ARG `resourcechanges` | What changed recently, and who changed it |
| `azure-portal-docs` | `TechArticle` | Microsoft Learn | How do I operate the portal |

Two tools extend plain retrieval:

- `azure_diagram` — deterministic Mermaid dependency graph, no model call.
- `azure_action` — Azure CLI commands grounded on retrieved, real resources.

*Satisfies R1–R3, R6–R8.*

## 2. Architecture

```mermaid
flowchart TB
    subgraph ingest["Ingestion (local, on demand)"]
        ARG[(Azure Resource Graph)]
        LRN[(Microsoft Learn)]
        EX1[azure_resources_to_schema.py]
        EX2[azure_insights_to_schema.py]
        EX3[learn_docs_to_schema.py]
        FILES[/"data/*.txt<br/>url TAB schema.org JSON"/]
        ARG --> EX1 --> FILES
        ARG --> EX2 --> FILES
        LRN --> EX3 --> FILES
    end

    subgraph index["Indexing"]
        LOAD[db_load --delete-site --force-recompute --batch-size 25]
        Q[(Qdrant, local, single writer)]
        FILES --> LOAD --> Q
    end

    subgraph serve["Serving (NLWeb clone + patch)"]
        ROUTER[ToolSelector]
        SEARCH[search]
        DIAG[azure_diagram]
        ACT[azure_action]
        Q --> SEARCH
        Q --> DIAG
        Q --> ACT
        ROUTER --> SEARCH
        ROUTER --> DIAG
        ROUTER --> ACT
    end

    AOAI[(Azure OpenAI<br/>chat + embedding, Entra ID)]
    AOAI -.-> LOAD
    AOAI -.-> ROUTER
    AOAI -.-> ACT

    UI[Web UI]
    REST["REST /ask"]
    MCP["MCP /mcp"]
    SEARCH --> UI & REST & MCP
    DIAG --> UI & REST & MCP
    ACT --> UI & REST & MCP
```

Ingestion is decoupled from serving by a plain text file contract, so an exporter can be rewritten or
added without touching the server, and the server can be rebuilt without re-querying Azure.

*Satisfies R5, R9.*

## 3. Repository layout

| Path | Responsibility |
|---|---|
| `ingest/azure_resources_to_schema.py` | Resource Graph inventory → Schema.org, with redaction |
| `ingest/azure_insights_to_schema.py` | Advisor, security assessments, change history → Schema.org |
| `ingest/learn_docs_to_schema.py` | Microsoft Learn table of contents → Schema.org |
| `ingest/refresh.sh` | Full re-export and reload of all five sites |
| `deploy/Dockerfile` | Container Apps image |
| `deploy/build.sh` | Image build from the patched clone, in ACR or locally |
| `deploy/nlweb-config.patch` | All modifications applied to the NLWeb clone |
| `deploy/setup-mcp-auth.sh` | Entra ID sign-in plus bearer token configuration |
| `deploy/env.example` | Template for `nlweb/.env` |
| `deploy/mcp.json.example` | VS Code MCP registration template |
| `tests/` | Unit tests for the exporters and checks on the documentation set |
| `.github/workflows/ci.yml` | Runs the tests and the script and template checks |

`nlweb/` (the clone) and `data/` (export output) are untracked.

## 4. Ingestion layer

### 4.1 Resource inventory

Authentication uses `DefaultAzureCredential` against scope `https://management.azure.com/.default`;
no key is stored. Queries are posted to
`https://management.azure.com/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01`.

```kql
// RESOURCE_QUERY
resources
| project id, name, type, kind, location, resourceGroup, subscriptionId, sku, tags, properties, identity

// CONTAINER_QUERY (only with --include-containers)
resourcecontainers
| project id, name, type, location, resourceGroup, subscriptionId, tags, properties
```

Paging uses `options.$top = 1000` and repeats while the response carries a `$skipToken`. When
`--subscription` is supplied, the request body carries a `subscriptions` array; otherwise every
readable subscription is included.

Call flow: `get_token` → `arg_query` → `to_schema_org` (which calls `service_names`, `portal_url`,
`build_description`, and `flatten`) → write.

`SERVICE_NAMES` maps 47 resource types to a `(Japanese, English)` pair. Both are written — the
Japanese name into `alternateName` and a property, the English name into `serviceType` — so that a
question in either language retrieves the item (NFR-8).

`portal_url` produces `https://portal.azure.com/#@<tenantId>/resource<resourceId>/overview`, which
doubles as the item's stable identity and as a link the user can click.

*Satisfies R1.*

### 4.2 Advisor, security, and changes

| Kind | Table | Filter |
|---|---|---|
| advisor | `advisorresources` | `type =~ 'microsoft.advisor/recommendations'` |
| security | `securityresources` | `type =~ 'microsoft.security/assessments'`, plus `tostring(properties.status.code) == 'Unhealthy'` unless `--include-healthy` |
| changes | `resourcechanges` | `changeTime > ago({days}d)`, ordered descending, `limit {limit}` |

Defaults: `--days 14` (the retention offered by Resource Graph) and `--limit 500`.

Unlike resources, several findings can share one target resource, so a naive portal URL would collide
and the loader would keep only the last item. `unique_portal_url` therefore appends a per-item
discriminator query parameter (`?nlweb=advisor-<name>`, `?nlweb=assessment-<name>`,
`?nlweb=change-<name>`). `write_site` additionally keeps a `seen` set keyed by URL and skips repeats.

`describe_changes` renders property diffs as prose plus structured properties, capped at
`MAX_CHANGED_PROPERTIES = 15`, with each before/after value truncated to 80 characters.

Bilingual lookup tables `CATEGORY_JA`, `IMPACT_JA`, `SEVERITY_JA`, and `CHANGE_TYPE_JA` supply the
Japanese values embedded in each item's name and properties.

*Satisfies R2, NFR-8.*

### 4.3 Documentation

`GET https://learn.microsoft.com/{locale}/{docset}/toc.json` is walked recursively by
`collect_toc_entries`. `absolute_url` normalizes each `href`: query strings and fragments are
stripped, empty and index-only references are dropped, absolute URLs pass through, root-relative
paths gain the locale prefix, and anything else is joined onto the docset base.

Articles are fetched by a `ThreadPoolExecutor` with `--workers 8` and a 60 second per-request timeout,
identifying as `nlweb-azure-docs-ingest/1.0`. A failure on one article is logged and skipped so a
single dead link cannot abort a run.

Extraction is regex-based rather than DOM-based, keeping the exporter dependency-free: `h1` becomes
`name` and `headline`, `h2` headings become `articleSection` after `NOISE_HEADINGS` filtering, and
`description`, `ms.topic`, and `ms.date` are read from meta tags. The description is capped at
`MAX_DESCRIPTION_CHARS = 900` and gains a trailing summary of the section headings so the embedding
reflects what the page actually covers.

That trailing summary and the `isPartOf` collection label are part of the embedded text, so they are
selected from a `LOCALIZATION` table keyed on the language part of `--locale` rather than written in
one language: an `en-us` docset is described in English and a `ja-jp` docset in Japanese. The
collection label is derived from the docset's last path segment (`azure/azure-monitor` becomes
`Azure Monitor`) and can be overridden with `--collection`. Ingesting a different docset or locale is
therefore a matter of arguments, not of edits.

*Satisfies R3.*

### 4.4 Data contract

Every exporter writes one item per line:

```
<url>\t<schema.org JSON>
```

This is the format `db_load` consumes, and it is the only coupling between ingestion and serving.

| Item type | Site | Distinguishing fields |
|---|---|---|
| `Service` | `azure-resources` | `alternateName`, `serviceType`, `category` (resource type), `areaServed` (location) |
| `Recommendation` | `azure-advisor` | `headline` (problem), `category`, `about` (target resource) |
| `Report` | `azure-security` | `headline` (assessment display name), `category`, `about` |
| `Event` | `azure-changes` | `startDate`, `category`, `about` |
| `TechArticle` | `azure-portal-docs` | `articleSection`, `inLanguage`, `isPartOf`, `publisher`, `genre`, `dateModified` |

All types share `@context`, `@type`, `@id`, `url`, `name`, `description`, and an `additionalProperty`
array of `PropertyValue` entries. `additionalProperty` is where machine-readable facts live — the ARM
resource identifier, resource type, resource group, subscription, SKU, tags, and flattened resource
properties. Section 5.4 relies on this array being present and machine-readable.

Resource items carry `azureResourceId`; insight items carry `targetResourceId` and a `findingType`
discriminator (`AdvisorRecommendation`, `SecurityAssessment`, `ResourceChange`).

*Satisfies R5.*

### 4.5 Redaction and size control

| Constant | Value | Effect |
|---|---|---|
| `SECRET_KEY_PATTERN` | `key\|password\|secret\|credential\|token\|connectionstring\|sas\|certificate\|thumbprint\|hash\|salt`, case-insensitive | Matching property names are dropped during `flatten` and skipped in `describe_changes` |
| `MAX_VALUE_CHARS` | 200 | Per-value truncation |
| `MAX_PROPERTY_ENTRIES` | 40 | Upper bound on flattened properties per item |
| `MAX_ITEM_CHARS` | 6000 | `additionalProperty` entries are popped until the serialized item fits |
| `MIN_DESCRIPTION_CHARS` | 200 | Floor for the description while shrinking |
| `MAX_CHANGED_PROPERTIES` | 15 | Upper bound on described change diffs |

Shrinking is done by `shrink_to_fit(item, keep)`, shared by both Azure exporters. The leading `keep`
entries of `additionalProperty` are the ones that identify the item — its ARM identifier, type,
resource group, subscription, and service names — and are never removed; only the open-ended tail
(SKU fields, tags, flattened properties, savings, categories, change diffs) is. When dropping the
whole tail still leaves the item oversized, the description is shortened down to
`MIN_DESCRIPTION_CHARS`, because it is then the only variable-length field left. The item therefore
always converges to the cap instead of being emitted oversized.

Redaction is name-based, not value-based. It is a deliberate over-approximation: dropping a harmless
property named `hash` is preferable to embedding a connection string into a vector index that is then
baked into a container image.

The size caps serve retrieval quality as much as safety. Section 10 explains why item size directly
drives per-query token consumption.

*Satisfies R4.*

## 5. Serving layer

### 5.1 Patch strategy

NLWeb is consumed as a shallow clone with `deploy/nlweb-config.patch` applied on top, rather than as a
fork. Everything this project changes — two new handler files, six configuration files, and two small
source changes — lives in one reviewable artifact, and upgrading upstream is a re-clone plus a
re-apply instead of a merge (NFR-7).

The patch also repairs `requirements.txt`, whose upstream reference to `code/python/requirements.txt`
predates the move to `AskAgent/python/`, and adds `.venv/` to `.dockerignore`.

### 5.2 Site registry

`config/sites.xml` declares the five sites with their `itemType` and a description stating which
questions each site answers. NLWeb uses these descriptions during site ranking, so they are written as
capability statements rather than as titles.

`config/config_retrieval.yaml` disables the upstream `nlweb_west` and `shopify` endpoints, for which
this deployment has no credentials.

`config/config_llm.yaml` sets the `low` tier to `gpt-4.1`, matching the `high` tier, because this
deployment provisions a single chat model.

*Satisfies R5, NFR-3.*

### 5.3 Tool routing

Three upstream behaviors had to change before the Azure tools became reachable from the web UI, which
always submits `site=all`.

**Aggregation.** With `aggregation_enabled: true`, `site=all` is interpreted as federated search: the
server asks `/who` which external NLWeb instances could answer, finds none, and returns without ever
querying the local index. Setting `aggregation_enabled: false` makes `site=all` mean "all local
sites", which is the desired behavior here.

**Tool selection under `site=all`.** With aggregation disabled, upstream `core/router.py` forces the
plain `search` tool whenever `site == "all"`. The patch adds a `tool_selection_for_all_sites` flag to
`NLWebConfig` in `core/config.py`, exposes it through
`AppConfig.is_tool_selection_for_all_sites_enabled()`, and makes the `ToolSelector` short-circuit
conditional on that flag. `config/config_nlweb.yaml` sets it to `true`.

**Prompt resolution for `site=all`.** `config/tools.xml` originally carried a `<Site id="all">`
section, and when such a section exists it takes precedence, so the `default` section is never read.
The patch renames it to `all_federated`, which makes `site=all` fall back to `default` where the Azure
tools are defined. The generic `details` and `compare` tools are set to `enabled="false"` because
`prompts.xml` defines their prompts only under `Site id="default"`; under `site=all` they resolve no
prompt and return an empty answer.

```mermaid
flowchart LR
    Q[Query, site=all] --> AGG{aggregation_enabled}
    AGG -->|true| WHO[federated /who] --> ZERO[0 candidates, no local search]
    AGG -->|false| FLAG{tool_selection_for_all_sites}
    FLAG -->|false| S[forced: search]
    FLAG -->|true| SEL[tool selection]
    SEL --> S2[search]
    SEL --> D[azure_diagram]
    SEL --> A[azure_action]
```

Tool selection is score-based: each enabled tool is scored 0–100 for the query, and the highest wins.
`azure_diagram` scores high on visualization intent (図, 構成図, 可視化, 依存関係, つながり,
アーキテクチャ, diagram, topology) and low on plain lookups. `azure_action` scores high on
operational intent (コマンド, CLI, スクリプト, どうやって, 手順, 変更したい, 止めたい, 消したい,
再起動) and low on find-or-list and conceptual questions.

*Satisfies R6, R7.1–R7.2, R8.1–R8.2.*

### 5.4 `azure_diagram`

Implemented in `methods/azure_diagram.py` as `AzureDiagramHandler`. It calls no language model: edges
are recovered from ARM resource identifiers that Azure itself embedded in resource properties, so the
same query always yields the same diagram at no inference cost (NFR-4).

| Constant | Value | Purpose |
|---|---|---|
| `RESOURCE_SITE` | `azure-resources` | Only the inventory site can contain ARM identifiers to link |
| `CANDIDATE_RESULTS` | 80 | Retrieved before trimming, so edges can be found beyond the final node set |
| `MAX_NODES` | 25 | Readability ceiling for the rendered diagram |
| `MAX_EDGES` | 60 | Bound on edge scanning and rendering |
| `MAX_LABEL_CHARS` | 34 | Mermaid label truncation |
| `SELF_ID_KEYS` | `azureResourceId`, `targetResourceId` | Identify the node itself, never an edge target |
| `CONTAINER_TYPES` | subscriptions, resource groups | Rendered as grouping, not as nodes |
| `ARM_ID_RE` | `/subscriptions/<uuid>/resourceGroups/<name>/providers/...` | Detects references inside property values |

Pipeline:

1. **Retrieve** up to `CANDIDATE_RESULTS` items from `RESOURCE_SITE`.
2. **`_build_nodes`** — parse each item's `additionalProperty` into a dict, read the self identifier
   from `SELF_ID_KEYS`, skip duplicates and `CONTAINER_TYPES`, and key nodes by lowercased resource
   identifier. Each node stores a Mermaid key (`n0`, `n1`, …), the display name, the kind (Japanese
   service name, falling back to the resource type), the group (resource group, or a placeholder for
   subscription-level resources), and the full property dict.
3. **`_build_edges`** — scan every property value of every node with `ARM_ID_RE` and resolve each hit
   through `_resolve`. Self-edges and duplicate pairs are dropped; scanning stops at `MAX_EDGES`. The
   edge label comes from `_edge_label`, which reduces a property path such as
   `properties.ipConfigurations[0].properties.subnet.id` to `subnet`.
4. **`_resolve`** — exact match on the lowercased identifier, otherwise a prefix match accepted only
   when exactly one node matches. Ambiguous prefixes yield no edge, trading recall for correctness
   (R7.5).
5. **`_trim`** — count connections per resource group, pick the busiest as the focus, then rank nodes
   by `(not in focus group, not connected)` and keep the top `MAX_NODES`. Edges referencing dropped
   nodes are removed.
6. **`_render`** — emit a `flowchart LR` with one `subgraph` per resource group, node labels of
   `name<br/>kind`, and labeled edges.

```mermaid
flowchart LR
  subgraph g0["rg-nlweb-azres"]
    n0["nlweb-azres<br/>Container Apps"]
    n1["acrnlweb<br/>Container Registry"]
  end
  n0 -->|registry| n1
```

*Satisfies R7.*

### 5.5 `azure_action`

Implemented in `methods/azure_action.py` as `AzureActionHandler`.

| Constant | Value | Purpose |
|---|---|---|
| `MAX_CONTEXT_RESOURCES` | 8 | Bounds prompt size and keeps the model focused |
| `LLM_TIMEOUT` | 30 | Seconds |
| `CONTEXT_FIELDS` | `resourceType`, `resourceGroup`, `subscriptionName`, `subscriptionId`, `location`, `sku.name`, `targetResourceType`, `targetResourceId` | The subset of properties a CLI command actually needs |

`do()` resolves the intent (from the tool's structured output, falling back to the decontextualized
query), searches for relevant resources, builds context through `_context`, calls the model, renders
through `_render`, and returns the retrieved resources as sources.

Grounding is the point of the design: `_context` reduces each retrieved item to a single line such as
`name=X | type=Y | rg=Z | sub=W`, and the prompt constrains the model to use only names, resource
groups, and subscriptions from that list. The model is not asked to recall Azure inventory; it is
asked to write commands over a supplied inventory.

The prompt's binding rules are:

- use only resources from the supplied list;
- for investigative intent, return read-only commands (`show` / `list`) only;
- for state-changing operations, always show a preview mechanism such as `what-if` or `--dry-run`
  where one exists;
- mark hard-to-reverse operations as destructive;
- write explanations in Japanese;
- return at most five commands.

The response schema is `{explanation, commands: [{purpose, command, destructive}]}`. `_render`
converts it to Markdown and attaches a visible warning to destructive entries.

The handler never executes a command. Keeping generation and execution separate means the service
needs only read access to Azure, and a prompt-injected instruction inside indexed data cannot cause a
mutation — it can at most cause text to be printed for the user to review.

*Satisfies R8.*

## 6. Deployment

`deploy/Dockerfile` is a single-stage build on `python:3.12-slim`. It installs
`AskAgent/python/requirements.txt`, copies `config/`, `static/`, and `AskAgent/`, sets
`PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`, and `NLWEB_LOGGING_PROFILE=production`, exposes
port 8000, and runs `python -m webserver.aiohttp_server` from `/app/AskAgent/python`.

Because `AskAgent/` is copied wholesale, the roughly 4 MB Qdrant store is baked into the image. The
cloud instance therefore never loads data: publishing new inventory is `refresh.sh` →
`deploy/build.sh` → `az containerapp update`. The build removes `/app/AskAgent/data/db/.lock`, since a
lock file captured from a running local server would otherwise block startup in the container.

`deploy/build.sh` takes the patched clone as its build context and runs `az acr build` when `ACR` is
set, or `docker build` otherwise. It refuses to build when the vector store is missing or empty, and
when a running local server still holds the store's lock, because both failures would otherwise only
surface after the image is live.

**Why Container Apps rather than App Service.** App Service dedicated plans, including F1, consume
virtual machine quota. Sandbox-class subscriptions frequently have an allocation of zero, which makes
every SKU uncreatable. Container Apps is serverless and unaffected.

The container app uses a system-assigned managed identity holding `AcrPull` on the registry and
`Cognitive Services OpenAI User` on the Azure OpenAI account. `AZURE_OPENAI_AUTH_METHOD=azure_ad`
keeps `AZURE_OPENAI_API_KEY` a placeholder, so the deployment also works where tenant policy forces
`disableLocalAuth: true`.

*Satisfies R11, NFR-5.*

## 7. Authentication

`deploy/setup-mcp-auth.sh` configures one application registration that serves both browser sign-in
and programmatic bearer access. It is idempotent: an existing registration matching `${APP}-auth` is
reused. The Azure CLI's well-known client identifier `04b07795-8ddb-461a-bbee-02f9e1bf7b46` is used
for pre-authorization.

| Setting | Value | Why |
|---|---|---|
| `signInAudience` | `AzureADMyOrg` | Single tenant |
| `web.redirectUris` | `https://<fqdn>/.auth/login/aad/callback` | Easy Auth callback |
| `web.implicitGrantSettings.enableIdTokenIssuance` | `true` | Easy Auth uses the hybrid flow (`code+id_token`); without this, browser sign-in returns 401 |
| `identifierUris` | `api://<appId>` | Gives clients an audience to request tokens for |
| `api.oauth2PermissionScopes` | `access_as_user` | Delegated scope requested by clients |
| `api.requestedAccessTokenVersion` | `2` | The default issues v1 tokens (`iss: sts.windows.net/...`), which Easy Auth rejects with 403 because it validates against the v2.0 issuer |
| `api.preAuthorizedApplications` | Azure CLI → `access_as_user` | Lets a developer obtain a token without administrator consent |
| `validation.allowedAudiences` | `api://<appId>`, `<appId>` | Both forms accepted |
| `defaultAuthorizationPolicy.allowedApplications` | Azure CLI, `<appId>` | An empty list rejects every caller with 403 |

Scope creation, token version, and pre-authorization are set through Microsoft Graph `PATCH` calls;
the audience and allowed-application lists are set by reading `authConfigs/current` from ARM
(`api-version=2024-03-01`), editing the JSON, and writing it back with `PUT`. Neither is reachable
through `az containerapp auth` alone: `--allowed-audiences` accepts only a single value, and
`az containerapp auth update --set` stringifies array elements including their quotes.

Easy Auth's "redirect or 401" decision applies only to *unauthenticated* requests:

| Request | Result |
|---|---|
| Browser user agent, no credentials | 302 to sign-in |
| curl or MCP client, no credentials | 401 |
| Any client with a valid bearer token | 200 |

Tokens are acquired with `az account get-access-token --scope "api://<appId>/access_as_user"`.
`--scope` rather than `--resource` is required, because `--resource` requests the `.default` scope,
which needs administrator consent.

`deploy/mcp.json.example` registers `nlweb-azure-local` (`http://localhost:8000/mcp`, no auth) and
`nlweb-azure-cloud` (the container app URL with `Authorization: Bearer ${input:nlwebToken}`), where
`nlwebToken` is a `promptString` input with `password: true` so the token is never stored in the
repository.

*Satisfies R9.4–R9.5, R10.*

## 8. Security

The indexed corpus is sensitive by construction: it contains resource names, ARM identifiers, regions,
SKUs, tags, configuration values, unresolved security findings, and — in change history — the user
principal names of the people who made changes. Three controls follow from that.

**Redaction at export.** `SECRET_KEY_PATTERN` (section 4.5) removes credential-shaped properties
before anything is written to disk or embedded.

**Untracked artifacts.** `.gitignore` excludes `nlweb/`, `data/`, `*.txt.gz`, `.env`, `.venv/`,
`__pycache__/`, `*.pyc`, and `.vscode/`. Because the vector store is baked into the container image
(section 6), the image itself inherits the same sensitivity as `data/`.

**Authenticated exposure.** Any public endpoint is protected by Easy Auth (section 7). This is a
requirement, not a recommendation, given what the endpoint returns.

Two properties limit blast radius further: every Azure query is read-only, and `azure_action` returns
text without executing it, so indexed content cannot drive a mutation.

*Satisfies R4, R10, NFR-5, NFR-6.*

## 9. Operations

`ingest/refresh.sh` runs under `set -euo pipefail`, so any failing step aborts the run rather than
leaving a partially reloaded index.

```mermaid
flowchart TB
    G{"pgrep app-aiohttp.py"} -->|found| STOP["exit 1: stop the server first"]
    G -->|not found| V[activate nlweb/.venv]
    V --> E1[export resources --include-containers]
    E1 --> E2[export insights --days CHANGE_DAYS]
    E2 --> E3[export docs --locale DOCS_LOCALE]
    E3 --> L["db_load x5<br/>--delete-site --force-recompute --batch-size 25"]
    L --> R[report reloaded sites]
```

The guard exists because the local Qdrant store permits a single writer: with the server running,
`db_load` fails on the lock. The script detects the running process and prints the `pkill` command
rather than failing obscurely later.

| Variable | Default |
|---|---|
| `NLWEB_RESOURCE_SITE` | `azure-resources` |
| `NLWEB_DOCS_SITE` | `azure-portal-docs` |
| `NLWEB_DOCS_LOCALE` | `ja-jp` |
| `NLWEB_CHANGE_DAYS` | `14` |

`--delete-site` on every load is what keeps the index truthful: resources deleted in Azure disappear
from the index because the site is rebuilt rather than merged.

Runtime configuration lives in `nlweb/.env`, templated by `deploy/env.example`:
`AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_AUTH_METHOD=azure_ad`,
`AZURE_OPENAI_API_KEY=unused-azure-ad-auth`, `NLWEB_LOGGING_PROFILE`, and `NLWEB_APPSDK_BASE_URL`.

`QDRANT_URL` and `QDRANT_API_KEY` are present in the template but commented out. Setting them points
NLWeb at a Qdrant server, which contradicts the file-backed store this design depends on: the image
would ship an empty index while `refresh.sh` wrote to a server the container never reads. They are
kept as documentation of the alternative, not as a default.

*Satisfies R12, R5.3.*

## 10. Constraints and trade-offs

**Embedding batch size.** `db_load` must be invoked with `--batch-size 25`. The default of 100 exceeds
the 60 second embedding request timeout and the load fails partway (NFR-2).

**Ranking cost and capacity.** NLWeb ranks by issuing one model call per candidate item, roughly 50 in
parallel, with the item's full JSON in each prompt — on the order of 75K tokens per query. On an
undersized deployment these calls exceed the 8 second default timeout in `core/llm.py`, and the
symptom is a result count that varies between identical queries. The remedies are to raise the chat
deployment capacity or to lower `MAX_ITEM_CHARS`, which is the direct link between section 4.5's size
caps and query behavior (NFR-1).

**Model compatibility.** NLWeb sends `temperature=0.7` and `max_tokens`. GPT-5 class models reject
both, requiring `max_completion_tokens` and accepting only `temperature=1`. `gpt-4.1` and
`gpt-4.1-mini` are the supported choices (NFR-3).

**Change history retention.** Fourteen days is imposed by Azure Resource Graph's `resourcechanges`
table, not by this system.

**Deterministic versus generative tools.** `azure_diagram` is deterministic and free but can only draw
relationships Azure already encoded as ARM identifiers in resource properties; relationships expressed
by name or convention are invisible to it. `azure_action` is generative and can express arbitrary
intent, but depends on retrieval quality for grounding. Splitting the two lets each fail in a
predictable way, which is how principle P2 in [vision.md](vision.md) is realised.

**Prefix matching in the diagram.** `_resolve` accepts a truncated identifier only when exactly one
node matches. Ambiguous references silently produce no edge — chosen because a missing edge is a
smaller defect than a wrong one.

## 11. Verification

The exporters are plain functions over dictionaries, so their behaviour is checked directly rather
than against Azure. `tests/test_ingest.py` imports the three scripts — `get_token` imports the Azure
SDK lazily so the modules load without credentials or dependencies — and asserts the redaction,
size-control, portal-URL uniqueness, bilingual-labelling, and TOC-resolution rules stated in R1–R4.

`tests/test_docs.py` checks the documentation set itself: that every document under `docs/` has a
`docs/l10n/<name>_ja.md` counterpart, that the two carry the same sequence of heading levels, and that
every relative Markdown link resolves. These were previously manual checks.

`.github/workflows/ci.yml` runs both modules with `python -m unittest`, parses every shell script with
`bash -n`, verifies the scripts are executable and the JSON templates are well formed, and reports —
without failing the build — when `deploy/nlweb-config.patch` no longer applies to upstream NLWeb, which
is the maintenance signal NFR-7 depends on.

## 12. Requirements traceability

| Design section | Requirements |
|---|---|
| 2. Architecture | R5, R9 |
| 4.1 Resource inventory | R1 |
| 4.2 Advisor, security, and changes | R2, NFR-8 |
| 4.3 Documentation | R3 |
| 4.4 Data contract | R5 |
| 4.5 Redaction and size control | R4 |
| 5.1 Patch strategy | NFR-7 |
| 5.2 Site registry | R5, NFR-3 |
| 5.3 Tool routing | R6, R7.1–R7.2, R8.1–R8.2 |
| 5.4 `azure_diagram` | R7, NFR-4 |
| 5.5 `azure_action` | R8 |
| 6. Deployment | R11, NFR-5 |
| 7. Authentication | R9.4–R9.5, R10 |
| 8. Security | R4, R10, NFR-5, NFR-6 |
| 9. Operations | R5.3, R12 |
| 10. Constraints and trade-offs | NFR-1, NFR-2, NFR-3, NFR-4 |
| 11. Verification | R1–R4, NFR-7, NFR-8 |
