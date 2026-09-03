# Requirements

## Introduction

This document specifies **what** the system must do. [vision.md](vision.md) states **why** the system
exists and what it deliberately is not; [design.md](design.md) specifies **how** these requirements
are met. Requirements are written as user stories with acceptance criteria in EARS notation
(`WHEN <trigger> THEN the system SHALL <response>`), so each criterion is individually verifiable.

**Scope.** Five data sources are converted into Schema.org items, embedded into a local Qdrant vector
store, and served through three channels: a web UI, a REST endpoint, and an MCP server. Two
Azure-specific tools extend plain retrieval — one draws a dependency diagram, the other proposes
Azure CLI commands grounded on resources that actually exist.

**Audience**: contributors extending the ingestion pipeline or the custom tools, and operators
deploying and refreshing the service.

## Glossary

| Term | Meaning |
|---|---|
| NLWeb | Upstream open-source natural language search server. Cloned, not forked; local changes are applied as a patch. |
| ARG | Azure Resource Graph. The read-only query service used for all Azure data collection. |
| Item | One Schema.org JSON object representing a single resource, finding, change, or article. |
| Site | A named collection of items inside NLWeb. This system registers five sites. |
| Tool | An NLWeb request handler selected per query. This system adds `azure_diagram` and `azure_action`. |
| MCP | Model Context Protocol. Lets VS Code and other clients call the service as a tool provider. |
| Easy Auth | Container Apps built-in authentication that validates tokens before the request reaches the app. |
| Qdrant | The local vector database NLWeb uses for embedding storage and retrieval. |
| db_load | NLWeb's loader that computes embeddings and writes items into a site. |

## Requirements

### R1: Azure resource inventory ingestion

**User Story:** As an Azure user, I want my actual subscription inventory exported into a searchable
format, so that I can ask about my own resources instead of reading generic documentation.

#### Acceptance Criteria

1. WHEN the resource exporter runs THEN the system SHALL query Azure Resource Graph for all resources
   accessible to the caller, projecting id, name, type, kind, location, resourceGroup, subscriptionId,
   sku, tags, properties, and identity.
2. WHEN the caller supplies one or more subscription identifiers THEN the system SHALL restrict the
   query to those subscriptions only.
3. WHEN the caller supplies no subscription identifier THEN the system SHALL include every
   subscription the caller can read.
4. WHEN a query response contains a continuation token THEN the system SHALL keep requesting further
   pages until no continuation token remains.
5. WHEN the container option is enabled THEN the system SHALL additionally export subscriptions and
   resource groups as items.
6. WHEN a resource row is converted THEN the system SHALL emit a Schema.org item whose type is
   `Service` and whose identifier and URL point at the resource's Azure Portal blade.
7. WHERE a resource type has a known service name THEN the system SHALL include both the Japanese and
   English service names, so that queries in either language match.
8. IF a resource row has no resource identifier THEN the system SHALL skip that row rather than emit
   an item without an identifier.
9. WHEN authenticating to Azure THEN the system SHALL use the ambient Azure credential chain and
   SHALL NOT require a stored key or secret.

### R2: Advisor, security, and change-history ingestion

**User Story:** As an Azure user, I want cost and security findings and recent changes to be
searchable alongside my inventory, so that one question can reach whichever source holds the answer.

#### Acceptance Criteria

1. WHEN the insights exporter runs without a kind filter THEN the system SHALL export Advisor
   recommendations, security assessments, and resource changes.
2. WHEN the caller restricts the export to specific kinds THEN the system SHALL export only those
   kinds.
3. WHEN exporting Advisor data THEN the system SHALL emit items of type `Recommendation` carrying the
   category, impact, problem, solution, target resource, and any potential savings.
4. WHEN exporting security data THEN the system SHALL emit items of type `Report` carrying the
   assessment status, severity, display name, and target resource.
5. WHERE the caller has not requested healthy findings THEN the system SHALL export only assessments
   whose status code is unhealthy.
6. WHEN exporting change history THEN the system SHALL emit items of type `Event` carrying the change
   type, timestamp, initiating principal, and the changed property paths.
7. WHEN a change-history window is requested THEN the system SHALL restrict results to changes newer
   than that window and SHALL cap the number of exported changes at the configured limit.
8. WHEN two findings would resolve to the same portal URL THEN the system SHALL make each URL unique
   by appending a per-item discriminator, so that no finding overwrites another during loading.
9. WHEN writing a site file THEN the system SHALL skip any item whose URL was already written.
10. WHEN exporting THEN the system SHALL translate category, impact, severity, and change type into
    Japanese alongside the original English value.

### R3: Azure Portal documentation ingestion

**User Story:** As an Azure user, I want Azure Portal how-to documentation in the same index as my
resources, so that "how do I do X" and "what do I have" are answered by one assistant.

#### Acceptance Criteria

1. WHEN the documentation exporter runs THEN the system SHALL retrieve the table of contents for the
   configured docset and locale and SHALL recursively collect every article reference within it.
2. WHEN resolving an article reference THEN the system SHALL produce an absolute URL and SHALL discard
   references that are empty or point only at an index.
3. WHEN fetching articles THEN the system SHALL fetch them concurrently using the configured worker
   count and SHALL identify itself with a dedicated user agent.
4. IF an individual article cannot be retrieved or parsed THEN the system SHALL skip that article and
   continue processing the remainder.
5. WHEN an article is converted THEN the system SHALL emit an item of type `TechArticle` carrying the
   page title, the meta description, the section headings, the content language, and — where present
   — the topic and last-modified date.
6. WHEN collecting section headings THEN the system SHALL exclude boilerplate headings such as "In
   this article" and "Next steps".
7. WHEN a description exceeds the configured length THEN the system SHALL truncate it.
8. WHERE a different docset or locale is supplied THEN the system SHALL ingest it without code
   changes, and the prose it generates — the section summary appended to the description and the
   collection label — SHALL be written in the language of the requested locale.

### R4: Secret redaction and item size control

**User Story:** As the owner of the subscription being indexed, I want credentials excluded and item
size bounded, so that exporting my inventory neither leaks secrets nor breaks the embedding pipeline.

#### Acceptance Criteria

1. WHEN flattening resource properties THEN the system SHALL exclude any property whose name matches
   the secret-name pattern, which covers keys, passwords, secrets, credentials, tokens, connection
   strings, SAS values, certificates, thumbprints, hashes, and salts.
2. WHEN describing a resource change THEN the system SHALL apply the same exclusion to changed
   property paths, so that neither the previous nor the new value of a secret is recorded.
3. WHEN a property value exceeds the maximum value length THEN the system SHALL truncate the value.
4. WHEN the number of flattened properties reaches the maximum entry count THEN the system SHALL stop
   adding further properties.
5. WHEN a serialized item exceeds the maximum item length THEN the system SHALL drop trailing
   additional properties until the item fits, while retaining the item's core identifying fields.
6. WHEN a resource change lists more changed properties than the configured maximum THEN the system
   SHALL describe only that many.
7. WHEN export artifacts are produced THEN the repository SHALL exclude them from version control,
   because they contain the real inventory.
8. IF dropping every droppable additional property still leaves a serialized item above the maximum
   item length THEN the system SHALL shorten the description until the item fits, down to a floor
   that keeps the description a usable sentence.

### R5: Vector indexing and site separation

**User Story:** As an operator, I want each data source loaded into its own named site, so that
questions can be scoped to one source and a reload of one source cannot corrupt another.

#### Acceptance Criteria

1. WHEN items are written to disk THEN the system SHALL use a line-oriented format pairing the item
   URL with its Schema.org JSON, which is the format the loader consumes.
2. WHEN loading data THEN the system SHALL load into five distinct sites: resources, Advisor,
   security, changes, and documentation.
3. WHEN a site is reloaded THEN the system SHALL delete the previous contents of that site and
   recompute embeddings, so that deleted Azure resources do not persist in the index.
4. WHEN invoking the loader THEN the system SHALL use an embedding batch size small enough to stay
   within the embedding request timeout.
5. WHEN sites are registered THEN each site SHALL declare its item type and a description that states
   what kinds of questions it answers.

### R6: Cross-source natural language search

**User Story:** As a user, I want to ask one question without choosing a data source, so that the
assistant decides whether the answer lives in my inventory, my findings, or the documentation.

#### Acceptance Criteria

1. WHEN a query is submitted without a specific site THEN the system SHALL search all locally indexed
   sites.
2. WHEN a query is submitted without a specific site THEN the system SHALL NOT attempt federated
   discovery of external NLWeb instances, because no external instance is configured and doing so
   returns zero candidates without ever searching the local index.
3. WHEN a query is submitted without a specific site THEN the system SHALL still perform tool
   selection, so that the Azure-specific tools remain reachable.
4. WHEN a query names a specific site THEN the system SHALL restrict retrieval to that site.
5. WHERE a general-purpose tool has no prompt defined for the requested site THEN that tool SHALL be
   disabled, so that it cannot be selected and return an empty answer.

### R7: Dependency diagram generation

**User Story:** As an Azure user, I want a diagram of how my resources connect, so that I can grasp an
unfamiliar resource group without clicking through the portal.

#### Acceptance Criteria

1. WHEN a query asks to visualize, diagram, or map resources or their dependencies THEN the system
   SHALL select the diagram tool.
2. WHEN a query only asks to list or find resources THEN the system SHALL NOT select the diagram tool.
3. WHEN the diagram tool runs THEN the system SHALL retrieve candidate resources from the resource
   inventory site only.
4. WHEN building the graph THEN the system SHALL treat each resource as a node and SHALL create an
   edge wherever one resource's properties contain another indexed resource's ARM identifier.
5. WHEN a referenced identifier matches a node only as a prefix THEN the system SHALL create the edge
   only if exactly one node matches, so that ambiguous references do not produce wrong edges.
6. WHEN building the graph THEN the system SHALL exclude self-referencing edges and duplicate edges.
7. WHEN a node represents a subscription or a resource group THEN the system SHALL render it as a
   grouping container rather than as a node.
8. WHEN the candidate graph exceeds the node or edge limit THEN the system SHALL focus on the resource
   group holding the most connections and SHALL prefer connected nodes when trimming.
9. WHEN rendering THEN the system SHALL emit a Mermaid flowchart in which nodes are grouped by
   resource group, node labels carry the resource name and service type, and edge labels name the
   referencing property.
10. WHEN the diagram tool runs THEN the system SHALL NOT call a language model, so that the same
    inputs always yield the same diagram at no inference cost.

### R8: Grounded Azure CLI command generation

**User Story:** As an Azure user, I want CLI commands written against my real resource names, so that
I can act on the answer without correcting hallucinated identifiers.

#### Acceptance Criteria

1. WHEN a query asks how to perform an operation, or asks for a command, script, or CLI syntax THEN
   the system SHALL select the action tool.
2. WHEN a query only asks to find or list resources, or asks a conceptual Azure question, THEN the
   system SHALL NOT select the action tool.
3. WHEN the action tool runs THEN the system SHALL retrieve matching resources and SHALL pass at most
   the configured number of them to the language model as context.
4. WHEN generating commands THEN the system SHALL instruct the model to use only resource names,
   resource groups, and subscriptions present in that context.
5. WHERE the user's intent is investigation THEN the generated commands SHALL be read-only.
6. WHERE a generated command modifies state and a preview mechanism exists THEN the response SHALL
   present that preview mechanism alongside the command.
7. WHEN a generated command is hard to reverse THEN the system SHALL mark it as destructive and SHALL
   render a visible warning.
8. WHEN rendering the answer THEN the system SHALL return an explanation and at most the configured
   number of commands.
9. WHEN the action tool completes THEN the system SHALL return commands as text and SHALL NOT execute
   them.
10. WHEN the action tool answers THEN the system SHALL cite the resources it used as sources.

### R9: Three access channels

**User Story:** As a user, I want to reach the same index from a browser, from scripts, and from my
editor, so that I am not forced into one interface.

#### Acceptance Criteria

1. WHEN the server runs THEN the system SHALL expose a browser-accessible web UI.
2. WHEN the server runs THEN the system SHALL expose a REST endpoint accepting a query, an optional
   site, and a streaming flag.
3. WHEN the server runs THEN the system SHALL expose an MCP endpoint offering tools to ask a question,
   list available sites, and identify which sites can answer a question.
4. WHEN an MCP client is configured THEN the repository SHALL provide a configuration template
   covering both a local server and an authenticated cloud server.
5. WHEN an MCP client configuration requires a token THEN the client SHALL prompt for it as masked
   input rather than storing it in the repository.

### R10: Authentication and access control

**User Story:** As the operator of a publicly reachable endpoint, I want both browser sign-in and
programmatic token access enforced by the platform, so that my inventory is not exposed anonymously.

#### Acceptance Criteria

1. WHEN the service is exposed publicly THEN access SHALL require Microsoft Entra ID authentication.
2. WHEN an unauthenticated request arrives from a browser THEN the platform SHALL redirect it to the
   sign-in page.
3. WHEN an unauthenticated request arrives from a non-browser client THEN the platform SHALL reject it
   with an unauthorized response.
4. WHEN a request carries a valid bearer token for the registered API THEN the platform SHALL allow it
   regardless of the client's user agent.
5. WHEN the application registration is configured THEN it SHALL issue identity tokens, because the
   platform sign-in flow requires them and browser sign-in otherwise fails.
6. WHEN the application registration is configured THEN it SHALL request version 2 access tokens,
   because the platform validates against the version 2 issuer and rejects version 1 tokens.
7. WHEN the application registration is configured THEN it SHALL expose a delegated scope and SHALL
   pre-authorize the Azure CLI for that scope, so that a developer can obtain a token without
   administrator consent.
8. WHEN the platform authentication policy is configured THEN it SHALL list the accepted audiences and
   the allowed client applications, because an empty allowed-application list rejects every caller.
9. WHEN the setup procedure is run repeatedly THEN it SHALL reuse an existing application registration
   rather than creating duplicates.

### R11: Deployment to Azure Container Apps

**User Story:** As an operator, I want a container deployment that avoids dedicated compute quota, so
that I can host the service in restricted subscriptions.

#### Acceptance Criteria

1. WHEN the service is deployed to Azure THEN it SHALL run on Azure Container Apps rather than on a
   plan that consumes virtual machine quota.
2. WHEN the container image is built THEN it SHALL contain the vector database contents, so that no
   data loading is required in the cloud environment.
3. WHEN the container starts THEN it SHALL not fail because of a stale vector store lock left in the
   image.
4. WHEN the container accesses Azure OpenAI THEN it SHALL authenticate with its managed identity and
   SHALL NOT use an API key.
5. WHEN the container pulls its image THEN it SHALL authenticate with its managed identity.
6. WHEN the deployment is updated THEN the operator SHALL be able to publish new data by rebuilding
   the image and updating the container app.

### R12: Data refresh operations

**User Story:** As an operator, I want one command that refreshes every source, so that keeping the
index current does not require remembering five invocations.

#### Acceptance Criteria

1. WHEN the refresh script runs THEN it SHALL export all five sources and load each into its site.
2. WHEN the local server is running THEN the refresh script SHALL stop before exporting and SHALL
   explain how to stop the server, because the local vector store permits a single writer.
3. WHEN any step of the refresh fails THEN the script SHALL stop rather than continue with partial
   data.
4. WHERE site names, documentation locale, or the change window are supplied through environment
   variables THEN the script SHALL use them and SHALL otherwise fall back to defaults.
5. WHEN the refresh completes THEN the script SHALL report which sites were reloaded.

## Non-Functional Requirements

| ID | Requirement |
|---|---|
| NFR-1 | **Ranking capacity.** Ranking issues one model call per candidate item with the item JSON in the prompt, so a single query can consume a large token budget. The chat deployment SHALL be provisioned with enough capacity that calls complete within the client timeout; otherwise result counts vary between identical queries. |
| NFR-2 | **Embedding throughput.** Loading SHALL use a batch size that completes within the embedding request timeout. |
| NFR-3 | **Model compatibility.** The system SHALL be run against a chat model that accepts a non-default temperature and a max-tokens parameter. Reasoning models that reject either are not supported. |
| NFR-4 | **Determinism where it matters.** Diagram generation SHALL be deterministic and SHALL NOT incur inference cost. |
| NFR-5 | **Least privilege.** All Azure data collection SHALL use read-only queries, and all service-to-service authentication SHALL use Entra ID identities rather than keys. |
| NFR-6 | **Data residency of exports.** Exported inventory SHALL remain untracked by version control and SHALL be treated as sensitive, since it contains resource names, identifiers, configuration values, unresolved security findings, and the identities of principals who made changes. |
| NFR-7 | **Upstream maintainability.** Local modifications to NLWeb SHALL be expressed as a patch against a shallow clone, so that upstream can be updated without merging a fork. |
| NFR-8 | **Bilingual retrieval.** Items SHALL carry Japanese and English labels for service names and classification values, so that questions in either language retrieve the same items. |

## Out of Scope

- Executing the Azure CLI commands the system generates. The system returns text only.
- Change history older than the retention window offered by Azure Resource Graph.
- Real-time synchronization. The index reflects the most recent refresh.
- Multi-tenant or multi-user isolation. All authenticated users see the same index.
- Modifying NLWeb beyond the configuration, routing flag, and two tool handlers described here.

## Traceability

| Requirement | Primary implementation |
|---|---|
| R1 | [ingest/azure_resources_to_schema.py](../ingest/azure_resources_to_schema.py) |
| R2 | [ingest/azure_insights_to_schema.py](../ingest/azure_insights_to_schema.py) |
| R3 | [ingest/learn_docs_to_schema.py](../ingest/learn_docs_to_schema.py) |
| R4 | [ingest/azure_resources_to_schema.py](../ingest/azure_resources_to_schema.py), [ingest/azure_insights_to_schema.py](../ingest/azure_insights_to_schema.py), [.gitignore](../.gitignore) |
| R5 | [ingest/refresh.sh](../ingest/refresh.sh), [deploy/nlweb-config.patch](../deploy/nlweb-config.patch) |
| R6 | [deploy/nlweb-config.patch](../deploy/nlweb-config.patch) |
| R7 | [deploy/nlweb-config.patch](../deploy/nlweb-config.patch) |
| R8 | [deploy/nlweb-config.patch](../deploy/nlweb-config.patch) |
| R9 | [deploy/mcp.json.example](../deploy/mcp.json.example), [deploy/Dockerfile](../deploy/Dockerfile) |
| R10 | [deploy/setup-mcp-auth.sh](../deploy/setup-mcp-auth.sh) |
| R11 | [deploy/Dockerfile](../deploy/Dockerfile), [deploy/build.sh](../deploy/build.sh), [README.md](../README.md) |
| R12 | [ingest/refresh.sh](../ingest/refresh.sh) |

## Verification

| Criteria | Automated check |
|---|---|
| R1, R2, R3, R4 | [tests/test_ingest.py](../tests/test_ingest.py) |
| Bilingual document parity and link validity | [tests/test_docs.py](../tests/test_docs.py) |
| All of the above, plus script and template well-formedness | [.github/workflows/ci.yml](../.github/workflows/ci.yml) |

Criteria that describe deployed infrastructure (R10, R11) or NLWeb's own request handling (R5–R9) are
verified by running the documented procedures against Azure, not in CI.
