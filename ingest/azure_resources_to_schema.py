#!/usr/bin/env python3
"""Export Azure resources (via Azure Resource Graph) as Schema.org JSON for NLWeb.

Output format: one line per resource, ``<portal-url>\\t<schema.org JSON>``,
which is the tab-separated format accepted by NLWeb's ``data_loading.db_load``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any

ARM_ENDPOINT = "https://management.azure.com"
ARG_API_VERSION = "2022-10-01"
ARM_SCOPE = "https://management.azure.com/.default"
PORTAL = "https://portal.azure.com"

# Values matching these key names are never exported.
SECRET_KEY_PATTERN = re.compile(
    r"key|password|secret|credential|token|connectionstring|sas|certificate|thumbprint|hash|salt",
    re.IGNORECASE,
)

MAX_PROPERTY_ENTRIES = 40
MAX_VALUE_CHARS = 200
MAX_ITEM_CHARS = 6000
# Below this the description no longer carries a useful sentence, so shrinking stops.
MIN_DESCRIPTION_CHARS = 200

# Japanese/English service names so that semantic search works in either language.
SERVICE_NAMES: dict[str, tuple[str, str]] = {
    "microsoft.compute/virtualmachines": ("仮想マシン", "Virtual Machine"),
    "microsoft.compute/virtualmachinescalesets": ("仮想マシンスケールセット", "Virtual Machine Scale Set"),
    "microsoft.compute/disks": ("マネージドディスク", "Managed Disk"),
    "microsoft.storage/storageaccounts": ("ストレージアカウント", "Storage Account"),
    "microsoft.web/sites": ("App Service / Function App", "App Service or Function App"),
    "microsoft.web/serverfarms": ("App Service プラン", "App Service Plan"),
    "microsoft.web/staticsites": ("Static Web Apps", "Static Web App"),
    "microsoft.app/containerapps": ("Container Apps", "Container App"),
    "microsoft.app/managedenvironments": ("Container Apps 環境", "Container Apps Environment"),
    "microsoft.containerservice/managedclusters": ("AKS クラスター", "Azure Kubernetes Service cluster"),
    "microsoft.containerregistry/registries": ("コンテナーレジストリ", "Container Registry"),
    "microsoft.keyvault/vaults": ("Key Vault", "Key Vault"),
    "microsoft.sql/servers": ("SQL Server 論理サーバー", "Azure SQL logical server"),
    "microsoft.sql/servers/databases": ("SQL Database", "Azure SQL Database"),
    "microsoft.documentdb/databaseaccounts": ("Cosmos DB アカウント", "Azure Cosmos DB account"),
    "microsoft.dbformysql/flexibleservers": ("MySQL フレキシブルサーバー", "MySQL Flexible Server"),
    "microsoft.dbforpostgresql/flexibleservers": ("PostgreSQL フレキシブルサーバー", "PostgreSQL Flexible Server"),
    "microsoft.cache/redis": ("Azure Cache for Redis", "Azure Cache for Redis"),
    "microsoft.cognitiveservices/accounts": ("Azure AI サービス / Azure OpenAI", "Azure AI Services or Azure OpenAI"),
    "microsoft.search/searchservices": ("Azure AI Search", "Azure AI Search service"),
    "microsoft.machinelearningservices/workspaces": ("Azure AI Foundry / ML ワークスペース", "Azure AI Foundry or ML workspace"),
    "microsoft.network/virtualnetworks": ("仮想ネットワーク", "Virtual Network"),
    "microsoft.network/networksecuritygroups": ("ネットワークセキュリティグループ", "Network Security Group"),
    "microsoft.network/publicipaddresses": ("パブリック IP アドレス", "Public IP Address"),
    "microsoft.network/loadbalancers": ("ロードバランサー", "Load Balancer"),
    "microsoft.network/applicationgateways": ("Application Gateway", "Application Gateway"),
    "microsoft.network/privateendpoints": ("プライベートエンドポイント", "Private Endpoint"),
    "microsoft.network/networkinterfaces": ("ネットワークインターフェイス", "Network Interface"),
    "microsoft.insights/components": ("Application Insights", "Application Insights"),
    "microsoft.operationalinsights/workspaces": ("Log Analytics ワークスペース", "Log Analytics Workspace"),
    "microsoft.eventhub/namespaces": ("Event Hubs 名前空間", "Event Hubs Namespace"),
    "microsoft.servicebus/namespaces": ("Service Bus 名前空間", "Service Bus Namespace"),
    "microsoft.apimanagement/service": ("API Management", "API Management"),
    "microsoft.logic/workflows": ("Logic Apps", "Logic App"),
    "microsoft.managedidentity/userassignedidentities": ("ユーザー割り当てマネージド ID", "User-assigned Managed Identity"),
    # `resourcecontainers` reports resource groups as
    # microsoft.resources/subscriptions/resourcegroups; the shorter form appears in
    # ARM IDs recovered from findings.
    "microsoft.resources/subscriptions/resourcegroups": ("リソースグループ", "Resource Group"),
    "microsoft.resources/resourcegroups": ("リソースグループ", "Resource Group"),
    "microsoft.resources/subscriptions": ("サブスクリプション", "Subscription"),
}

RESOURCE_QUERY = """
resources
| project id, name, type, kind, location, resourceGroup, subscriptionId, sku, tags, properties, identity
"""

CONTAINER_QUERY = """
resourcecontainers
| project id, name, type, location, resourceGroup, subscriptionId, tags, properties
"""


def get_token() -> str:
    # Imported lazily so the conversion helpers can be exercised without the SDK.
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential().get_token(ARM_SCOPE).token


def arg_query(token: str, query: str, subscriptions: list[str] | None) -> list[dict[str, Any]]:
    """Run a Resource Graph query, following $skipToken pagination."""
    url = f"{ARM_ENDPOINT}/providers/Microsoft.ResourceGraph/resources?api-version={ARG_API_VERSION}"
    rows: list[dict[str, Any]] = []
    skip_token: str | None = None

    while True:
        options: dict[str, Any] = {"resultFormat": "objectArray", "$top": 1000}
        if skip_token:
            options["$skipToken"] = skip_token
        body: dict[str, Any] = {"query": query, "options": options}
        if subscriptions:
            body["subscriptions"] = subscriptions

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.load(resp)
        except urllib.error.HTTPError as exc:
            sys.exit(f"Resource Graph query failed ({exc.code}): {exc.read().decode('utf-8', 'replace')[:500]}")

        rows.extend(payload.get("data", []))
        skip_token = payload.get("$skipToken")
        if not skip_token:
            return rows


def flatten(value: Any, prefix: str = "", out: dict[str, str] | None = None) -> dict[str, str]:
    """Flatten nested structures to dotted scalar paths, dropping secret-looking keys."""
    if out is None:
        out = {}
    if len(out) >= MAX_PROPERTY_ENTRIES:
        return out

    if isinstance(value, dict):
        for key, val in value.items():
            if SECRET_KEY_PATTERN.search(key):
                continue
            flatten(val, f"{prefix}.{key}" if prefix else key, out)
    elif isinstance(value, list):
        scalars = [v for v in value if isinstance(v, str | int | float | bool)]
        if scalars:
            out[prefix] = ", ".join(str(v) for v in scalars)[:MAX_VALUE_CHARS]
        else:
            for i, item in enumerate(value[:5]):
                flatten(item, f"{prefix}[{i}]", out)
    elif value not in (None, "", [], {}):
        text = str(value)
        if len(text) <= MAX_VALUE_CHARS:
            out[prefix] = text
    return out


def service_names(resource_type: str) -> tuple[str, str]:
    return SERVICE_NAMES.get(resource_type.lower(), (resource_type, resource_type))


def shrink_to_fit(item: dict[str, Any], keep: int) -> dict[str, Any]:
    """Shrink an item until it serializes within ``MAX_ITEM_CHARS``.

    Trailing ``additionalProperty`` entries go first; the leading ``keep`` entries
    identify the item and are never dropped. If the item still does not fit, the
    description is shortened, because it is the only remaining variable-length field.
    """
    def size() -> int:
        return len(json.dumps(item, ensure_ascii=False))

    properties = item.setdefault("additionalProperty", [])
    while size() > MAX_ITEM_CHARS and len(properties) > keep:
        properties.pop()

    while size() > MAX_ITEM_CHARS and len(item.get("description") or "") > MIN_DESCRIPTION_CHARS:
        current = item["description"]
        item["description"] = current[: max(MIN_DESCRIPTION_CHARS, int(len(current) * 0.9))]
    return item


def portal_url(resource_id: str, tenant_id: str | None) -> str:
    tenant_part = f"#@{tenant_id}" if tenant_id else "#"
    return f"{PORTAL}/{tenant_part}/resource{resource_id}/overview"


def build_description(row: dict[str, Any], sub_name: str, props: dict[str, str]) -> str:
    ja, en = service_names(row.get("type", ""))
    parts = [
        f"{row.get('name')} は Azure の{ja}（{en}, {row.get('type')}）です。",
        f"サブスクリプション「{sub_name}」のリソースグループ「{row.get('resourceGroup') or '-'}」、"
        f"リージョン {row.get('location') or '-'} に配置されています。",
    ]
    if row.get("kind"):
        parts.append(f"kind は {row['kind']} です。")
    sku = row.get("sku") or {}
    if isinstance(sku, dict) and sku.get("name"):
        tier = f"/{sku['tier']}" if sku.get("tier") else ""
        parts.append(f"SKU は {sku['name']}{tier} です。")
    tags = row.get("tags") or {}
    if tags:
        parts.append("タグ: " + ", ".join(f"{k}={v}" for k, v in tags.items()) + "。")
    for key in ("provisioningState", "publicNetworkAccess", "state", "status"):
        if key in props:
            parts.append(f"{key} は {props[key]} です。")
    return " ".join(parts)


def to_schema_org(row: dict[str, Any], sub_names: dict[str, str], tenant_id: str | None) -> dict[str, Any] | None:
    resource_id = row.get("id")
    if not resource_id:
        return None

    resource_type = row.get("type", "")
    ja, en = service_names(resource_type)
    sub_name = sub_names.get(row.get("subscriptionId", ""), row.get("subscriptionId", ""))
    props = flatten(row.get("properties"))
    url = portal_url(resource_id, tenant_id)

    additional = [
        {"@type": "PropertyValue", "name": name, "value": value}
        for name, value in (
            ("azureResourceId", resource_id),
            ("resourceType", resource_type),
            ("resourceGroup", row.get("resourceGroup")),
            ("subscriptionName", sub_name),
            ("subscriptionId", row.get("subscriptionId")),
            ("location", row.get("location")),
            ("kind", row.get("kind")),
            ("serviceNameJa", ja),
            ("serviceNameEn", en),
        )
        if value
    ]
    # Everything above identifies the resource; only what follows may be dropped.
    core_property_count = len(additional)

    sku = row.get("sku") or {}
    if isinstance(sku, dict):
        for field in ("name", "tier", "size", "capacity"):
            if sku.get(field) is not None:
                additional.append({"@type": "PropertyValue", "name": f"sku.{field}", "value": str(sku[field])})

    for key, value in (row.get("tags") or {}).items():
        additional.append({"@type": "PropertyValue", "name": f"tag.{key}", "value": str(value)})

    for key, value in props.items():
        additional.append({"@type": "PropertyValue", "name": f"properties.{key}", "value": value})

    item: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Service",
        "@id": url,
        "url": url,
        "name": row.get("name"),
        "alternateName": f"{row.get('name')} ({ja})",
        "serviceType": en,
        "category": resource_type,
        "areaServed": row.get("location"),
        "description": build_description(row, sub_name, props),
        "additionalProperty": additional,
    }

    # Keep the embedded text within the embedding model's context window.
    return shrink_to_fit(item, keep=core_property_count)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="azure_resources.txt", help="Output file path")
    parser.add_argument("--subscription", action="append", dest="subscriptions",
                        help="Subscription ID to include (repeatable; default: all accessible)")
    parser.add_argument("--include-containers", action="store_true",
                        help="Also export subscriptions and resource groups as items")
    args = parser.parse_args()

    token = get_token()

    sub_rows = arg_query(token, CONTAINER_QUERY, args.subscriptions)
    sub_names = {
        r["subscriptionId"]: r["name"]
        for r in sub_rows
        if r.get("type", "").lower() == "microsoft.resources/subscriptions" and r.get("subscriptionId")
    }
    tenant_id = next(
        (r.get("properties", {}).get("tenantId") for r in sub_rows if isinstance(r.get("properties"), dict)),
        None,
    )

    rows = arg_query(token, RESOURCE_QUERY, args.subscriptions)
    if args.include_containers:
        rows += sub_rows

    written = 0
    parent = os.path.dirname(os.path.abspath(args.output))
    os.makedirs(parent, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as handle:
        for row in rows:
            item = to_schema_org(row, sub_names, tenant_id)
            if item is None:
                continue
            handle.write(f"{item['url']}\t{json.dumps(item, ensure_ascii=False)}\n")
            written += 1

    print(f"Wrote {written} resources to {args.output} (tenant={tenant_id}, subscriptions={len(sub_names)})")


if __name__ == "__main__":
    main()
