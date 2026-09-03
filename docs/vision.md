# Vision

## 1. Thesis

> Not *"make the Azure portal conversational"*, but
> *"make an organisation's Azure operational knowledge conversational from anywhere, including the portal."*

The value of NLWeb for Azure is not that it replaces [Azure Copilot](https://learn.microsoft.com/azure/copilot/overview).
It is that it turns Azure operational knowledge into a **discovery layer the operating organisation
owns**, reachable from outside the portal as well as inside it.

Natural language search over Azure resources alone overlaps with Azure Copilot. The value grows when
live inventory, Advisor recommendations, Defender findings, change history, Microsoft Learn — and
eventually internal runbooks and incident records — sit on one retrieval surface reachable through a
web UI, a REST endpoint, and MCP.

## 2. Problem

**The portal is navigation-first.** Hundreds of services and thousands of resource types mean that
answering "what changed yesterday" or "what can I stop paying for" first requires knowing where to
look.

**One operational question spans several blades.** Inventory, recommendations, security posture,
change history, and documentation are each authoritative and each separate. Joining them is manual.

**The knowledge that decides the action is not in Azure at all.** *Who owns this resource, and what
breaks if it stops* exists in no Azure API. It exists only in the organisation.

## 3. Positioning

"Providing NLWeb for the Azure portal" has two readings, and they differ decisively in value.

| Reading | Description | Assessment |
|---|---|---|
| A | Replace portal operations with natural language | Collides head-on with Azure Copilot; little to win |
| B | Turn the portal from a *UI that is searched* into a *UI that answers* | **This is where the distinct value lies** |

**This project commits to reading B.** Every decision below follows from it.

## 4. Value proposition

### 4.1 From intent to information

A user reaches the answer without knowing service names or the portal's information architecture.

### 4.2 One answer across separated signals

Four questions that are normally four destinations become one retrieval surface: *what exists*,
*what is wrong*, *what changed*, *how to fix it*. See [design.md](design.md) section 1 for the site
mapping.

### 4.3 Every answer is a doorway back to the portal

Documents are keyed by their portal URL, so an answer is also the shortest path to the affected
resource's own blade. NLWeb is therefore not a substitute for the portal — it is an entrance to it.
This amplifies the portal rather than competing with it.

### 4.4 Semantic search works in Japanese and English

Service names carry both languages at ingestion time, so a question in either language retrieves the
same items even though ARM identifiers are English-only. Resolving localisation inside the index
matters materially for non-English operations teams.

### 4.5 Deterministic where determinism is possible

Relationship diagrams are derived from identifiers that Azure already recorded, with no model call.
Command generation is grounded on retrieved resources that actually exist, and is never executed.
Separating *what can be computed* from *what must be generated* is what makes the system
trustworthy enough for operational use.

### 4.6 The same knowledge through three channels

A web UI, REST, and MCP share one index. MCP in particular lets editors, agents, and internal
automation operate on the *same* Azure context — a structural difference from a portal-resident
assistant.

### 4.7 Organisation-specific knowledge can be added

Internal standards, naming conventions, runbooks, known incidents, and ownership tables can join the
same surface. This is the capability a general-purpose assistant cannot reach.

## 5. Relationship to Azure Copilot

Azure Copilot already provides real-time Azure context, Azure Resource Graph query authoring, CLI
generation, troubleshooting, and confirmed actions. NLWeb for Azure is therefore positioned
alongside it, not against it.

| Azure Copilot | NLWeb for Azure |
|---|---|
| A portal experience operated by Microsoft | A knowledge base operated by the adopting organisation |
| Centred on Azure services | Spans Azure plus internal information |
| Portal and mobile | Web, REST, and MCP |
| Real-time query and action | Indexed retrieval and safe proposals |
| General purpose | Purpose, data, and answer format are all designable |

Specific Azure Copilot limits change as the product evolves, so this document deliberately records
only the **durable** difference: *ownership* of the knowledge base and *reach* beyond the portal.
The single most valuable consequence is that questions Azure has no API for — ownership, blast
radius, internal procedure — become answerable.

## 6. Product principles

| ID | Principle | Realised as |
|---|---|---|
| P1 | **Propose, do not act.** Generated commands are returned as text and never executed. | [requirements.md](requirements.md) R8, Out of Scope |
| P2 | **Deterministic where possible, generative only where necessary.** | NFR-4, [design.md](design.md) 5.4–5.5 |
| P3 | **Grounded in what exists.** Resource names and identifiers are never invented. | R8 |
| P4 | **The portal is the destination, not the competitor.** Answers link back into it. | R1–R2 |
| P5 | **Bilingual by construction.** | NFR-8 |
| P6 | **Upstream stays upstream.** Local changes are a patch, not a fork. | NFR-7 |
| P7 | **Collected inventory is sensitive by default.** Read-only collection, redaction, never version-controlled. | NFR-5, NFR-6, R4 |

## 7. Target scenarios

1. **Incident triage** — "What changed around the time of the outage?" Change history including the
   acting principal, resource configuration, and dependency graph in a single question.
2. **Governance review** — Unresolved security findings, shaped into something distributable.
3. **Cost review** — Reduction candidates together with what stopping them would affect.
4. **Onboarding** — A newcomer grasps the shape of an environment conversationally.
5. **Agent integration** — MCP supplies accurate resource identifiers to other automation.

## 8. Boundaries

Stated here at the level of positioning; the enforceable exclusions live in
[requirements.md](requirements.md) Out of Scope.

- **Not a control plane.** The system answers and proposes; it does not change Azure.
- **Not real-time.** The index reflects the most recent refresh, so anything asking "what is true
  right now" needs Azure Resource Graph alongside it.
- **Not yet multi-tenant.** All authenticated users share one index built with the collecting
  identity's permissions. This is sound for individual and small-team use and insufficient for
  organisational rollout.
- **Not a fork.** Upstream NLWeb is cloned and patched.

## 9. What determines success

The authorisation model is the deciding factor. Until per-user filtering aligns what a signed-in
user sees with what Azure RBAC grants them, this remains a personal and small-team system. Freshness
and ranking cost are the next two constraints, and both are addressable within the current
architecture. If one investment is chosen, it should be authorisation.

## 10. Related documents

| Document | Role |
|---|---|
| vision.md (this document) | **Why** the system exists, and what it deliberately is not |
| [requirements.md](requirements.md) | **What** the system must do |
| [design.md](design.md) | **How** the requirements are met |
