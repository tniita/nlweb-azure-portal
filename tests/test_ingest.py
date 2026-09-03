"""Unit tests for the ingestion scripts.

The scripts are standalone entry points, so the module directory is put on the
import path rather than turning ``ingest/`` into a package.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ingest"))

import azure_insights_to_schema as insights  # noqa: E402
import azure_resources_to_schema as resources  # noqa: E402
import learn_docs_to_schema as docs  # noqa: E402


class ServiceNamesTest(unittest.TestCase):
    """R1.7: known resource types carry both a Japanese and an English name."""

    def test_resource_group_type_reported_by_resourcecontainers(self):
        # `resourcecontainers` reports this type, not microsoft.resources/resourcegroups.
        self.assertEqual(
            resources.service_names("microsoft.resources/subscriptions/resourceGroups"),
            ("リソースグループ", "Resource Group"),
        )

    def test_subscription(self):
        self.assertEqual(
            resources.service_names("Microsoft.Resources/subscriptions"),
            ("サブスクリプション", "Subscription"),
        )

    def test_unknown_type_falls_back_to_the_type_itself(self):
        self.assertEqual(
            resources.service_names("contoso.widgets/things"),
            ("contoso.widgets/things", "contoso.widgets/things"),
        )


class FlattenTest(unittest.TestCase):
    """R4.1-R4.4: secrets are excluded and flattening is bounded."""

    def test_secret_named_properties_are_dropped(self):
        flat = resources.flatten({
            "primaryKey": "s3cr3t",
            "adminPassword": "s3cr3t",
            "connectionString": "s3cr3t",
            "sasToken": "s3cr3t",
            "certificateThumbprint": "s3cr3t",
            "publicNetworkAccess": "Disabled",
        })
        self.assertEqual(flat, {"publicNetworkAccess": "Disabled"})

    def test_nested_secrets_are_dropped(self):
        flat = resources.flatten({"encryption": {"keyVaultKeyUri": "https://x", "enabled": True}})
        self.assertEqual(flat, {"encryption.enabled": "True"})

    def test_long_values_are_truncated(self):
        flat = resources.flatten({"note": ["a" * 500, "b" * 500]})
        self.assertLessEqual(len(flat["note"]), resources.MAX_VALUE_CHARS)

    def test_entry_count_is_capped(self):
        flat = resources.flatten({f"p{i}": i for i in range(resources.MAX_PROPERTY_ENTRIES * 3)})
        self.assertLessEqual(len(flat), resources.MAX_PROPERTY_ENTRIES)


class ShrinkToFitTest(unittest.TestCase):
    """R4.5: an emitted item always fits, and identity survives the shrinking."""

    @staticmethod
    def _item(property_count, description_chars):
        return {
            "@id": "https://portal.azure.com/#/resource/x/overview",
            "name": "vm-a",
            "description": "あ" * description_chars,
            "additionalProperty": [
                {"@type": "PropertyValue", "name": f"p{i}", "value": "v" * 150}
                for i in range(property_count)
            ],
        }

    def test_trailing_properties_are_dropped_until_it_fits(self):
        item = resources.shrink_to_fit(self._item(80, 100), keep=3)
        self.assertLessEqual(len(json.dumps(item, ensure_ascii=False)), resources.MAX_ITEM_CHARS)

    def test_core_properties_are_never_dropped(self):
        item = resources.shrink_to_fit(self._item(80, 100), keep=5)
        self.assertGreaterEqual(len(item["additionalProperty"]), 5)

    def test_description_is_shortened_when_properties_alone_are_not_enough(self):
        item = self._item(6, 20000)
        resources.shrink_to_fit(item, keep=6)
        self.assertLessEqual(len(json.dumps(item, ensure_ascii=False)), resources.MAX_ITEM_CHARS)
        self.assertEqual(len(item["additionalProperty"]), 6)

    def test_shrinking_stops_before_emptying_the_description(self):
        item = self._item(0, 20000)
        resources.shrink_to_fit(item, keep=0)
        self.assertGreaterEqual(len(item["description"]), resources.MIN_DESCRIPTION_CHARS)


class ResourceItemTest(unittest.TestCase):
    ROW = {
        "id": ("/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-a"
               "/providers/Microsoft.Compute/virtualMachines/vm-a"),
        "name": "vm-a",
        "type": "Microsoft.Compute/virtualMachines",
        "location": "japaneast",
        "resourceGroup": "rg-a",
        "subscriptionId": "00000000-0000-0000-0000-000000000000",
        "sku": {"name": "Standard_D2s_v5"},
        "tags": {"env": "prod"},
        "properties": {"provisioningState": "Succeeded", "adminPassword": "s3cr3t"},
    }

    def _item(self):
        return resources.to_schema_org(self.ROW, {self.ROW["subscriptionId"]: "sub-a"}, "tenant-1")

    def test_rows_without_an_id_are_skipped(self):
        # R1.8
        self.assertIsNone(resources.to_schema_org({"name": "orphan"}, {}, None))

    def test_item_is_a_service_pointing_at_the_portal_blade(self):
        # R1.6
        item = self._item()
        self.assertEqual(item["@type"], "Service")
        self.assertTrue(item["url"].startswith("https://portal.azure.com/#@tenant-1/resource/subscriptions/"))
        self.assertEqual(item["@id"], item["url"])

    def test_both_service_names_are_present(self):
        # R1.7
        names = {p["name"]: p["value"] for p in self._item()["additionalProperty"]}
        self.assertEqual(names["serviceNameJa"], "仮想マシン")
        self.assertEqual(names["serviceNameEn"], "Virtual Machine")

    def test_secrets_do_not_reach_the_item(self):
        # R4.1
        self.assertNotIn("s3cr3t", json.dumps(self._item(), ensure_ascii=False))


class InsightsTest(unittest.TestCase):
    SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
    TARGET = (f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-a"
              "/providers/Microsoft.Storage/storageAccounts/sta")

    def test_portal_urls_are_unique_per_finding(self):
        # R2.8
        first = insights.unique_portal_url(self.TARGET, "tenant-1", "advisor-1")
        second = insights.unique_portal_url(self.TARGET, "tenant-1", "advisor-2")
        self.assertNotEqual(first, second)
        self.assertIn("#", first)

    def test_resource_type_is_recovered_from_an_arm_id(self):
        self.assertEqual(insights.resource_type_of(self.TARGET), "Microsoft.Storage/storageAccounts")

    def test_advisor_item_carries_translated_category_and_impact(self):
        # R2.3, R2.10
        row = {
            "id": "/advisor/1",
            "name": "rec-1",
            "subscriptionId": self.SUBSCRIPTION,
            "resourceGroup": "rg-a",
            "properties": {
                "category": "Cost",
                "impact": "High",
                "resourceMetadata": {"resourceId": self.TARGET},
                "shortDescription": {"problem": "Idle disk", "solution": "Delete it"},
                "extendedProperties": {"annualSavingsAmount": "120", "savingsCurrency": "USD"},
            },
        }
        item = insights.advisor_to_schema(row, {}, "tenant-1")
        names = {p["name"]: p["value"] for p in item["additionalProperty"]}
        self.assertEqual(item["@type"], "Recommendation")
        self.assertEqual(names["categoryJa"], "コスト")
        self.assertEqual(names["impactJa"], "高")
        self.assertEqual(names["impact"], "High")

    def test_security_item_reports_status_and_severity(self):
        # R2.4
        row = {
            "id": "/assessments/1",
            "name": "assess-1",
            "subscriptionId": self.SUBSCRIPTION,
            "resourceGroup": "rg-a",
            "properties": {
                "displayName": "Storage should deny public access",
                "resourceDetails": {"Id": self.TARGET},
                "status": {"code": "Unhealthy"},
                "metadata": {"severity": "High"},
            },
        }
        item = insights.security_to_schema(row, {}, "tenant-1")
        names = {p["name"]: p["value"] for p in item["additionalProperty"]}
        self.assertEqual(item["@type"], "Report")
        self.assertEqual(names["status"], "Unhealthy")
        self.assertEqual(names["severityJa"], "高")

    def test_change_item_excludes_secret_property_paths(self):
        # R2.6, R4.2
        row = {
            "id": "/changes/1",
            "name": "change-1",
            "subscriptionId": self.SUBSCRIPTION,
            "resourceGroup": "rg-a",
            "changeTime": "2026-01-02T03:04:05Z",
            "properties": {
                "targetResourceId": self.TARGET,
                "changeType": "Update",
                "changeAttributes": {"changedBy": "someone@example.com", "changedByType": "User"},
                "changes": {
                    "properties.accessKey": {"previousValue": "old", "newValue": "s3cr3t"},
                    "properties.allowBlobPublicAccess": {"previousValue": "true", "newValue": "false"},
                },
            },
        }
        item = insights.change_to_schema(row, {}, "tenant-1")
        serialized = json.dumps(item, ensure_ascii=False)
        self.assertEqual(item["@type"], "Event")
        self.assertNotIn("s3cr3t", serialized)
        self.assertIn("allowBlobPublicAccess", serialized)

    def test_changed_properties_are_capped(self):
        # R4.6
        changes = {f"properties.p{i}": {"previousValue": "a", "newValue": "b"} for i in range(50)}
        _, entries = insights.describe_changes(changes)
        self.assertLessEqual(len(entries), insights.MAX_CHANGED_PROPERTIES)

    def test_duplicate_urls_are_written_once(self):
        # R2.9
        item = {"url": "https://portal.azure.com/#/x", "name": "a"}
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "out.txt")
            written = insights.write_site(path, [dict(item), dict(item), None])
            self.assertEqual(written, 1)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(len(handle.readlines()), 1)


class LearnDocsTest(unittest.TestCase):
    """R3: ingestion is driven by the docset and locale, not by hardcoded text."""

    def test_absolute_url_resolution(self):
        self.assertEqual(
            docs.absolute_url("dashboards", "ja-jp", "azure/azure-portal"),
            "https://learn.microsoft.com/ja-jp/azure/azure-portal/dashboards",
        )
        self.assertEqual(
            docs.absolute_url("/azure/other/page", "en-us", "azure/azure-portal"),
            "https://learn.microsoft.com/en-us/azure/other/page",
        )

    def test_index_and_empty_references_are_discarded(self):
        # R3.2
        for href in ("", "./", "index"):
            self.assertIsNone(docs.absolute_url(href, "ja-jp", "azure/azure-portal"))

    def test_collection_name_follows_the_locale(self):
        # R3.8
        self.assertEqual(
            docs.collection_name("azure/azure-portal", "ja-jp"),
            "Azure Portal のドキュメント (Microsoft Learn)",
        )
        self.assertEqual(
            docs.collection_name("azure/azure-monitor", "en-us"),
            "Azure Monitor documentation (Microsoft Learn)",
        )

    def test_unknown_locale_falls_back_to_english(self):
        self.assertEqual(docs.localization("de-de"), docs.LOCALIZATION["en"])

    def test_toc_entries_are_collected_recursively(self):
        # R3.1
        toc = [{"toc_title": "A", "href": "a", "children": [{"toc_title": "B", "href": "b"}]}]
        self.assertEqual(docs.collect_toc_entries(toc, []), [("A", "a"), ("B", "b")])

    def test_boilerplate_headings_are_excluded(self):
        # R3.6
        for heading in ("この記事の内容", "In this article", "次のステップ", "Next steps"):
            self.assertIn(heading, docs.NOISE_HEADINGS)


if __name__ == "__main__":
    unittest.main()
