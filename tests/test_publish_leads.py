import unittest

from scripts.publish_leads import validated_rows


class PublishLeadsTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"state": "TX", "county": "Anderson", "year": 2021, "leads": [{
            "victim_name": "Synthetic Victim", "incident_date": "2021-10-10",
            "source_url": "https://example.org/report", "locator": "Page 1",
            "basis": "Synthetic source records an intimate partner relationship.",
        }]}

    def test_county_aliases_share_the_published_identity(self):
        from_name = validated_rows(self.manifest, "Texas", "Anderson County", 2021)
        from_code = validated_rows(self.manifest, "TX", "48001", 2021)
        self.assertEqual(from_name, from_code)
        self.assertEqual(len(from_code), 1)
        self.assertTrue(next(iter(from_code)).startswith("TX-2021-"))

    def test_wrong_scope_and_duplicate_entries_fail_before_publication(self):
        with self.assertRaisesRegex(ValueError, "scope"):
            validated_rows(self.manifest, "TX", "Dallas", 2021)
        self.manifest["leads"].append(self.manifest["leads"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validated_rows(self.manifest, "TX", "Anderson", 2021)
