#!/usr/bin/env python3
"""Export Azure Advisor recommendations, Defender for Cloud assessments and recent
resource changes as Schema.org JSON for NLWeb.

These all come from Azure Resource Graph, so the auth and query plumbing in
``azure_resources_to_schema`` is reused as-is. Output is the same
``<portal-url>\\t<schema.org JSON>`` format accepted by ``data_loading.db_load``.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

from azure_resources_to_schema import (
    CONTAINER_QUERY,
    MAX_VALUE_CHARS,
    SECRET_KEY_PATTERN,
    arg_query,
    flatten,
    get_token,
    portal_url,
    service_names,
    shrink_to_fit,
)

MAX_CHANGED_PROPERTIES = 15

ADVISOR_QUERY = """
advisorresources
| where type =~ 'microsoft.advisor/recommendations'
| project id, name, subscriptionId, resourceGroup, properties
"""

SECURITY_QUERY_TEMPLATE = """
securityresources
| where type =~ 'microsoft.security/assessments'
{status_filter}
| project id, name, subscriptionId, resourceGroup, properties
"""

CHANGES_QUERY_TEMPLATE = """
resourcechanges
| extend changeTime = todatetime(properties.changeAttributes.timestamp)
| where changeTime > ago({days}d)
| project id, subscriptionId, resourceGroup, changeTime, properties
| order by changeTime desc
| limit {limit}
"""

CATEGORY_JA = {
    "Cost": "コスト",
    "Security": "セキュリティ",
    "Reliability": "信頼性",
    "HighAvailability": "高可用性",
    "Performance": "パフォーマンス",
    "OperationalExcellence": "オペレーショナルエクセレンス",
}
IMPACT_JA = {"High": "高", "Medium": "中", "Low": "低"}
SEVERITY_JA = {"High": "高", "Medium": "中", "Low": "低"}
CHANGE_TYPE_JA = {"Create": "作成", "Update": "更新", "Delete": "削除"}


def unique_portal_url(resource_id: str, tenant_id: str | None, discriminator: str) -> str:
    """Portal link to the affected resource, made unique per finding.

    The vector store keys documents by URL, and one resource can have several
    findings. The discriminator goes in the query string, which sits before the
    fragment the portal actually routes on, so the link still opens the resource.
    """
    prefix, _, fragment = portal_url(resource_id, tenant_id).partition("#")
    return f"{prefix}?nlweb={discriminator}#{fragment}"


def resource_name(resource_id: str) -> str:
    return resource_id.rstrip("/").rsplit("/", 1)[-1] if resource_id else "-"


def resource_type_of(resource_id: str) -> str:
    """Recover ``Provider/type`` from an ARM resource ID."""
    segments = resource_id.split("/providers/")
    if len(segments) < 2:
        return ""
    parts = segments[-1].split("/")
    return "/".join([parts[0]] + parts[1::2][:2]) if len(parts) >= 2 else parts[0]


def target_label(target_id: str, raw_name: str | None, sub_names: dict[str, str]) -> str:
    """Subscription-scoped findings name their target with a bare GUID."""
    name = raw_name or resource_name(target_id)
    return sub_names.get(name, name)


def describe_service(target_type: str) -> str:
    ja, en = service_names(target_type)
    if ja == en == target_type:
        return target_type
    return f"{ja}（{en}, {target_type}）"


def prop(name: str, value: Any) -> dict[str, str] | None:
    if value in (None, "", [], {}):
        return None
    return {"@type": "PropertyValue", "name": name, "value": str(value)[:MAX_VALUE_CHARS]}


def finalize(item: dict[str, Any], extras: list[dict[str, str] | None] | None = None) -> dict[str, Any]:
    """Attach the droppable tail and shrink the item to the size limit.

    ``additionalProperty`` on the incoming item holds the fields that identify the
    finding; ``extras`` holds the open-ended tail (savings, categories, changed
    properties) that may be discarded when the item is too large.
    """
    core = [p for p in item["additionalProperty"] if p]
    item["additionalProperty"] = core + [p for p in (extras or []) if p]
    return shrink_to_fit(item, keep=len(core))


def advisor_to_schema(row: dict[str, Any], sub_names: dict[str, str], tenant_id: str | None) -> dict[str, Any] | None:
    props = row.get("properties") or {}
    target_id = (props.get("resourceMetadata") or {}).get("resourceId") or row.get("id", "")
    if not target_id:
        return None

    category = props.get("category") or "-"
    impact = props.get("impact") or "-"
    cat_ja = CATEGORY_JA.get(category, category)
    impact_ja = IMPACT_JA.get(impact, impact)
    short = props.get("shortDescription") or {}
    problem = short.get("problem") or "(説明なし)"
    solution = short.get("solution") or ""
    sub_name = sub_names.get(row.get("subscriptionId", ""), row.get("subscriptionId", ""))
    target = target_label(target_id, props.get("impactedValue"), sub_names)
    target_type = props.get("impactedField") or resource_type_of(target_id)
    ja, _ = service_names(target_type)
    extended = flatten(props.get("extendedProperties"))

    sentences = [
        f"{target} に対する Azure Advisor の{cat_ja}（{category}）推奨事項です。影響度は{impact_ja}（{impact}）。",
        f"問題: {problem}",
    ]
    if solution:
        sentences.append(f"推奨アクション: {solution}")
    sentences.append(
        f"対象は {describe_service(target_type)} で、サブスクリプション「{sub_name}」の"
        f"リソースグループ「{row.get('resourceGroup') or '-'}」にあります。"
    )
    annual = extended.get("annualSavingsAmount")
    if annual:
        currency = extended.get("savingsCurrency", "")
        sentences.append(f"想定される年間削減額は {annual} {currency} です。")

    item = {
        "@context": "https://schema.org",
        "@type": "Recommendation",
        "@id": unique_portal_url(target_id, tenant_id, f"advisor-{row.get('name')}"),
        "url": unique_portal_url(target_id, tenant_id, f"advisor-{row.get('name')}"),
        "name": f"[Advisor/{cat_ja}/影響度{impact_ja}] {problem}（{target}）",
        "headline": problem,
        "category": category,
        "about": target,
        "description": " ".join(sentences),
        "additionalProperty": [
            prop("findingType", "AdvisorRecommendation"),
            prop("category", category),
            prop("categoryJa", cat_ja),
            prop("impact", impact),
            prop("impactJa", impact_ja),
            prop("solution", solution),
            prop("targetResourceName", target),
            prop("targetResourceType", target_type),
            prop("targetResourceId", target_id),
            prop("resourceGroup", row.get("resourceGroup")),
            prop("subscriptionName", sub_name),
            prop("serviceNameJa", ja),
            prop("lastUpdated", (props.get("lastUpdated") or "")[:10]),
        ],
    }
    return finalize(item, [prop(f"savings.{k}", v) for k, v in extended.items()])


def security_to_schema(row: dict[str, Any], sub_names: dict[str, str], tenant_id: str | None) -> dict[str, Any] | None:
    props = row.get("properties") or {}
    target_id = (props.get("resourceDetails") or {}).get("Id") or row.get("id", "")
    if not target_id:
        return None

    metadata = props.get("metadata") or {}
    status = props.get("status") or {}
    code = status.get("code") or "-"
    severity = metadata.get("severity") or status.get("severity") or "-"
    sev_ja = SEVERITY_JA.get(severity, severity)
    display = props.get("displayName") or metadata.get("displayName") or row.get("name") or "(名称なし)"
    sub_name = sub_names.get(row.get("subscriptionId", ""), row.get("subscriptionId", ""))
    target = target_label(target_id, None, sub_names)
    target_type = resource_type_of(target_id)
    ja, _ = service_names(target_type)

    sentences = [
        f"{target} は Microsoft Defender for Cloud のセキュリティ推奨事項「{display}」で "
        f"{code} と評価されています。重大度は{sev_ja}（{severity}）。",
    ]
    if metadata.get("description"):
        sentences.append(f"説明: {metadata['description']}")
    if metadata.get("remediationDescription"):
        sentences.append(f"修復方法: {metadata['remediationDescription']}")
    if status.get("cause") or status.get("description"):
        sentences.append(f"理由: {status.get('cause') or ''} {status.get('description') or ''}".strip())
    sentences.append(
        f"対象は {describe_service(target_type)} で、サブスクリプション「{sub_name}」の"
        f"リソースグループ「{row.get('resourceGroup') or '-'}」にあります。"
    )

    url = unique_portal_url(target_id, tenant_id, f"assessment-{row.get('name')}")
    item = {
        "@context": "https://schema.org",
        "@type": "Report",
        "@id": url,
        "url": url,
        "name": f"[セキュリティ/{code}/重大度{sev_ja}] {display}（{target}）",
        "headline": display,
        "category": "Security",
        "about": target,
        "description": " ".join(s for s in sentences if s),
        "additionalProperty": [
            prop("findingType", "SecurityAssessment"),
            prop("status", code),
            prop("severity", severity),
            prop("severityJa", sev_ja),
            prop("assessmentName", display),
            prop("targetResourceName", target),
            prop("targetResourceType", target_type),
            prop("targetResourceId", target_id),
            prop("resourceGroup", row.get("resourceGroup")),
            prop("subscriptionName", sub_name),
            prop("serviceNameJa", ja),
        ],
    }
    return finalize(item, [prop(f"category.{i}", c) for i, c in enumerate(metadata.get("categories") or [])])


def describe_changes(changes: dict[str, Any]) -> tuple[str, list[dict[str, str] | None]]:
    """Render ``properties.changes`` as prose plus PropertyValue entries."""
    phrases: list[str] = []
    entries: list[dict[str, str] | None] = []
    for path, detail in list(changes.items())[:MAX_CHANGED_PROPERTIES]:
        if SECRET_KEY_PATTERN.search(path) or not isinstance(detail, dict):
            continue
        before = str(detail.get("previousValue", ""))[:80] or "(なし)"
        after = str(detail.get("newValue", ""))[:80] or "(なし)"
        phrases.append(f"{path}: {before} → {after}")
        entries.append(prop(f"changed.{path}", f"{before} -> {after}"))
    return "、".join(phrases), entries


def change_to_schema(row: dict[str, Any], sub_names: dict[str, str], tenant_id: str | None) -> dict[str, Any] | None:
    props = row.get("properties") or {}
    target_id = props.get("targetResourceId") or ""
    if not target_id:
        return None

    attrs = props.get("changeAttributes") or {}
    change_type = props.get("changeType") or "-"
    change_ja = CHANGE_TYPE_JA.get(change_type, change_type)
    timestamp = str(row.get("changeTime") or attrs.get("timestamp") or "")
    sub_name = sub_names.get(row.get("subscriptionId", ""), row.get("subscriptionId", ""))
    target = target_label(target_id, None, sub_names)
    target_type = props.get("targetResourceType") or resource_type_of(target_id)
    ja, _ = service_names(target_type)
    changed_by = attrs.get("changedBy") or "(不明)"
    diff_text, diff_entries = describe_changes(props.get("changes") or {})

    sentences = [
        f"{target} は {describe_service(target_type)} です。",
        f"{timestamp} に{change_ja}（{change_type}）されました。",
        f"変更者は {changed_by}（{attrs.get('changedByType') or '-'}）です。",
        f"サブスクリプション「{sub_name}」のリソースグループ「{row.get('resourceGroup') or '-'}」の変更です。",
    ]
    if diff_text:
        sentences.append(f"変更されたプロパティ: {diff_text}。")

    url = unique_portal_url(target_id, tenant_id, f"change-{row.get('name') or abs(hash(row.get('id', '')))}")
    item = {
        "@context": "https://schema.org",
        "@type": "Event",
        "@id": url,
        "url": url,
        "name": f"[変更/{change_ja}] {target} - {timestamp[:19]}",
        "startDate": timestamp[:10],
        "category": "ResourceChange",
        "about": target,
        "description": " ".join(sentences),
        "additionalProperty": [
            prop("findingType", "ResourceChange"),
            prop("changeType", change_type),
            prop("changeTypeJa", change_ja),
            prop("changeTime", timestamp),
            prop("changedBy", changed_by),
            prop("changedByType", attrs.get("changedByType")),
            prop("changesCount", attrs.get("changesCount")),
            prop("correlationId", attrs.get("correlationId")),
            prop("targetResourceName", target),
            prop("targetResourceType", target_type),
            prop("targetResourceId", target_id),
            prop("resourceGroup", row.get("resourceGroup")),
            prop("subscriptionName", sub_name),
            prop("serviceNameJa", ja),
        ],
    }
    return finalize(item, diff_entries)


def write_site(path: str, items: list[dict[str, Any] | None]) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    seen: set[str] = set()
    written = 0
    with open(path, "w", encoding="utf-8") as handle:
        for item in items:
            if item is None or item["url"] in seen:
                continue
            seen.add(item["url"])
            handle.write(f"{item['url']}\t{json.dumps(item, ensure_ascii=False)}\n")
            written += 1
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="data")
    parser.add_argument("--kind", action="append", choices=["advisor", "security", "changes"],
                        help="Which dataset to export (repeatable; default: all)")
    parser.add_argument("--subscription", action="append", dest="subscriptions",
                        help="Subscription ID to include (repeatable; default: all accessible)")
    parser.add_argument("--days", type=int, default=14, help="Change history window (ARG retains 14 days)")
    parser.add_argument("--limit", type=int, default=500, help="Maximum number of changes to export")
    parser.add_argument("--include-healthy", action="store_true",
                        help="Also export security assessments that are passing or not applicable")
    args = parser.parse_args()

    kinds = args.kind or ["advisor", "security", "changes"]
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

    if "advisor" in kinds:
        rows = arg_query(token, ADVISOR_QUERY, args.subscriptions)
        path = os.path.join(args.output_dir, "azure_advisor.txt")
        count = write_site(path, [advisor_to_schema(r, sub_names, tenant_id) for r in rows])
        print(f"Wrote {count} Advisor recommendations to {path}")

    if "security" in kinds:
        status_filter = "" if args.include_healthy else "| where tostring(properties.status.code) == 'Unhealthy'"
        rows = arg_query(token, SECURITY_QUERY_TEMPLATE.format(status_filter=status_filter), args.subscriptions)
        path = os.path.join(args.output_dir, "azure_security.txt")
        count = write_site(path, [security_to_schema(r, sub_names, tenant_id) for r in rows])
        print(f"Wrote {count} security assessments to {path}")

    if "changes" in kinds:
        query = CHANGES_QUERY_TEMPLATE.format(days=args.days, limit=args.limit)
        rows = arg_query(token, query, args.subscriptions)
        path = os.path.join(args.output_dir, "azure_changes.txt")
        count = write_site(path, [change_to_schema(r, sub_names, tenant_id) for r in rows])
        print(f"Wrote {count} resource changes to {path}")


if __name__ == "__main__":
    main()
