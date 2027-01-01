import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import monitor  # noqa: E402

STATE = {"mode": "ok", "hits": 0}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        STATE["hits"] += 1
        mode = STATE["mode"]
        if self.path.startswith("/flaky") and STATE["hits"] == 1:
            mode = "broken"
        if mode == "broken":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"error")
            return
        if mode == "blank":
            body = b"<html><head><title>x</title></head><body></body></html>"
        else:
            body = b"<html><head><title>SupportStackPricing</title></head><body>waitlist.supportstackpricing.com <input type=\"email\"></body></html>" + b" " * 20000
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if mode != "noheaders":
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "frame-ancestors *")
        self.end_headers()
        self.wfile.write(body)


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        with open(os.path.join(HERE, "targets.json")) as f:
            cls.cfg = json.load(f)
        cls.cfg["defaults"]["retry_delay_seconds"] = 0

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def target(self, path="/"):
        return {"id": "t", "site": "local", "url": "http://127.0.0.1:%d%s" % (self.port, path), "kind": "public",
                "markers": ["SupportStackPricing", "type=\"email\""], "min_bytes": 15000}

    def run_check(self, mode, path="/"):
        STATE["mode"] = mode
        STATE["hits"] = 0
        return monitor.run_with_retries(lambda: monitor.check_page_once(self.target(path), self.cfg), 3, 0)

    def test_ok(self):
        p, w, info = self.run_check("ok")
        self.assertEqual(p, [])
        self.assertEqual(info["attempts"], 1)

    def test_server_error_fails_after_retries(self):
        p, w, info = self.run_check("broken")
        self.assertTrue(any("HTTP 500" in x for x in p))
        self.assertEqual(info["attempts"], 3)

    def test_blank_page_detected(self):
        p, w, info = self.run_check("blank")
        self.assertTrue(any("missing" in x for x in p))

    def test_missing_security_headers_detected(self):
        p, w, info = self.run_check("noheaders")
        self.assertTrue(any("frame-ancestors" in x for x in p))

    def test_transient_failure_recovers(self):
        p, w, info = self.run_check("ok", "/flaky")
        self.assertEqual(p, [])
        self.assertEqual(info["attempts"], 2)
        self.assertIn("recovered_after_failures", info)

    def test_unreachable(self):
        t = {"id": "x", "site": "x", "url": "http://127.0.0.1:9/", "kind": "public", "markers": [], "min_bytes": 1}
        p, w, info = monitor.check_page_once(t, self.cfg)
        self.assertTrue(p)

    def test_paid_and_api_targets(self):
        import json, os
        from unittest import mock
        here = os.path.dirname(os.path.abspath(monitor.__file__))
        with open(os.path.join(here, "targets.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertNotIn("buy.stripe.com", json.dumps(cfg))
        paid = [t for t in cfg["pages"] if t["kind"] == "paid"]
        self.assertEqual(len(paid), 5)
        for t in paid:
            attr = "data-checkout" if t["site"] == "marginpayout.com" else "data-checkout-plan"
            for plan in ("monthly", "annual"):
                self.assertIn('%s="%s"' % (attr, plan), t["markers"])
        health = [t for t in cfg["pages"] if t["url"] == "https://api.shintakeco.com/health"]
        self.assertEqual(len(health), 1)
        def response(status, body):
            return {"ok": True, "status": status, "headers": {}, "body": body, "elapsed_ms": 10, "chain": [], "final_url": health[0]["url"]}
        cases = [
            (200, b'{"ok":true,"service":"shintake-account-api"}', True),
            (200, b'{"ok":false,"service":"shintake-account-api"}', False),
            (503, b'{"ok":true,"service":"shintake-account-api"}', False),
        ]
        for status, body, expected in cases:
            with mock.patch.object(monitor, "fetch", return_value=response(status, body)):
                problems, _, _ = monitor.check_page_once(health[0], cfg)
            self.assertEqual(not problems, expected, (status, body, problems))

    def test_canonical_external(self):
        self.assertEqual(monitor.canonical_external("https://payhip.com/b/1Pf6G?utm_source=a&utm_content=b"), "https://payhip.com/b/1Pf6G")
        self.assertEqual(monitor.canonical_external("https://x.com/?fpr=abc&utm_source=a"), "https://x.com/?fpr=abc")


if __name__ == "__main__":
    unittest.main()
