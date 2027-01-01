import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import browser_check as bc  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CompareTests(unittest.TestCase):
    def test_exact_text(self):
        self.assertIsNone(bc.compare({"sel": "x", "text": "$19.72"}, "$19.72"))
        self.assertIsNotNone(bc.compare({"sel": "x", "text": "$19.72"}, "$19.73"))

    def test_whitespace_and_nbsp(self):
        self.assertIsNone(bc.compare({"sel": "x", "text": "$302/mo"}, "\u00a0$302/mo\n"))

    def test_contains_all(self):
        self.assertIsNone(bc.compare({"sel": "x", "contains_all": ["Zendesk", "$1,915/mo"]}, "CURRENT: Zendesk ... $1,915/mo"))
        self.assertIsNotNone(bc.compare({"sel": "x", "contains_all": ["Zendesk", "$1,915/mo"]}, "Zendesk $1,900/mo"))

    def test_count(self):
        self.assertIsNone(bc.compare({"sel": "x", "count": 10}, "", 10))
        self.assertIsNotNone(bc.compare({"sel": "x", "count": 10}, "", 9))

    def test_negative_minus_sign(self):
        self.assertIsNone(bc.compare({"sel": "x", "text": "\u2212$97.26"}, "\u2212$97.26"))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, "browser_targets.json"), encoding="utf-8") as f:
            self.cfg = json.load(f)

    def test_all_sites_have_calculators(self):
        sites = {c["site"] for c in self.cfg["calculators"]}
        self.assertEqual(sites, {"marginpayout.com", "globalhiringcost.com", "supportstackpricing.com", "opsstackpricing.com", "creatorstackpricing.com"})

    def test_purchase_buttons(self):
        pages = self.cfg["purchase_pages"]
        self.assertEqual(len(pages), 5)
        hrefs = [b["href"] for p in pages for b in p["buttons"]]
        self.assertEqual(len(hrefs), 10)
        self.assertEqual(len(set(hrefs)), 10)
        for h in hrefs:
            self.assertRegex(h, r"^https://buy\.stripe\.com/[A-Za-z0-9]+$")
        for p in pages:
            for b in p["buttons"]:
                self.assertTrue(b["payment_link_id"].startswith("plink_"))

    def test_scenarios_have_expectations(self):
        for c in self.cfg["calculators"]:
            self.assertTrue(c["scenarios"], c["id"])
            for s in c["scenarios"]:
                self.assertTrue(s["expect"], c["id"])


if __name__ == "__main__":
    unittest.main()
