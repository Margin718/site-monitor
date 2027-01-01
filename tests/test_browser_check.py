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
        self.assertEqual(sum(len(p["buttons"]) for p in pages), 10)
        for p in pages:
            self.assertEqual([b["checkout_plan"] for b in p["buttons"]], ["monthly", "annual"])
            attr = "data-checkout" if p["site"] == "marginpayout.com" else "data-checkout-plan"
            for b in p["buttons"]:
                self.assertEqual(b["checkout_attribute"], attr)
                self.assertNotIn("href", b)
        self.assertNotIn("buy.stripe.com", json.dumps(self.cfg))

    def test_checkout_script_detection_is_read_only(self):
        import browser_check
        from unittest import mock
        responses = {
            "https://example.com/a.js": (200, 'import "./b.js"; const path="/v1/checkout/session";'),
            "https://example.com/b.js": (200, 'const api="https://api.shintakeco.com";'),
            "https://example.com/c.js": (200, 'const nothing=1;'),
        }
        with mock.patch.object(browser_check, "api_get", side_effect=lambda u: responses[u]) as get:
            self.assertTrue(browser_check.checkout_script_loaded("https://example.com/", ["/a.js"], self.cfg))
            self.assertFalse(browser_check.checkout_script_loaded("https://example.com/", ["/c.js"], self.cfg))
            for call in get.call_args_list:
                self.assertNotIn("/v1/checkout/session", call.args[0])

    def test_scenarios_have_expectations(self):
        for c in self.cfg["calculators"]:
            self.assertTrue(c["scenarios"], c["id"])
            for s in c["scenarios"]:
                self.assertTrue(s["expect"], c["id"])


if __name__ == "__main__":
    unittest.main()
