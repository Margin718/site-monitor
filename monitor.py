#!/usr/bin/env python3
"""Always-on monitoring checks for the five public sites and the shared waitlist API.

Modes:
  uptime  - frequent check: status, response time, content markers, security headers,
            paid-app assets, waitlist API health, sitemaps, TLS certificate expiry, DNS.
  daily   - deep check: every URL in the sitemaps, robots.txt, internal links,
            outbound links (affiliate / official pricing / payment links), domain expiry.

Uses only the Python standard library. Never submits forms or writes data anywhere.
Exit code 0 = OK (warnings allowed), 1 = confirmed failure, 2 = monitor itself crashed.
"""
import argparse
import concurrent.futures
import datetime as dt
import gzip
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
JST = dt.timezone(dt.timedelta(hours=9))
MAX_BODY = 4_000_000


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def fmt_jst(t):
    return t.astimezone(JST).strftime("%Y-%m-%d %H:%M JST")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(NoRedirect)


def fetch(url, ua, timeout, max_redirects=5):
    """GET a URL, following redirects manually. Returns dict."""
    chain = []
    current = url
    start = time.monotonic()
    for _ in range(max_redirects + 1):
        req = urllib.request.Request(current, method="GET", headers={
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip",
            "Cache-Control": "no-cache",
        })
        try:
            resp = _opener.open(req, timeout=timeout)
            status = resp.status
            headers = resp.headers
            body = resp.read(MAX_BODY)
            resp.close()
        except urllib.error.HTTPError as e:
            status = e.code
            headers = e.headers
            try:
                body = e.read(MAX_BODY)
            except Exception:
                body = b""
        except (socket.timeout, TimeoutError):
            return {"ok": False, "error": "timeout", "status": None, "elapsed_ms": int((time.monotonic() - start) * 1000), "chain": chain, "final_url": current}
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            kind = "dns" if isinstance(reason, socket.gaierror) else ("tls" if isinstance(reason, ssl.SSLError) else "connect")
            if isinstance(reason, (socket.timeout, TimeoutError)):
                kind = "timeout"
            return {"ok": False, "error": "%s: %s" % (kind, reason), "status": None, "elapsed_ms": int((time.monotonic() - start) * 1000), "chain": chain, "final_url": current}
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "status": None, "elapsed_ms": int((time.monotonic() - start) * 1000), "chain": chain, "final_url": current}
        if status in (301, 302, 303, 307, 308) and headers.get("Location"):
            nxt = urllib.parse.urljoin(current, headers.get("Location"))
            chain.append({"url": current, "status": status, "location": nxt})
            current = nxt
            continue
        if headers.get("Content-Encoding", "").lower() == "gzip" and body:
            try:
                body = gzip.decompress(body)
            except Exception:
                pass
        return {
            "ok": True, "status": status, "headers": {k.lower(): v for k, v in headers.items()},
            "body": body, "elapsed_ms": int((time.monotonic() - start) * 1000), "chain": chain, "final_url": current,
        }
    return {"ok": False, "error": "too many redirects", "status": None, "elapsed_ms": int((time.monotonic() - start) * 1000), "chain": chain, "final_url": current}


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.ids = set()
        self.base = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("name"):
            self.ids.add(a["name"])
        if tag == "base" and a.get("href"):
            self.base = a["href"]
        if tag in ("a", "area") and a.get("href"):
            self.links.append(("a", a["href"]))
        elif tag == "link" and a.get("href") and "stylesheet" in (a.get("rel") or ""):
            self.links.append(("asset", a["href"]))
        elif tag == "script" and a.get("src"):
            self.links.append(("asset", a["src"]))


def parse_html(body):
    p = LinkParser()
    try:
        p.feed(body.decode("utf-8", errors="replace"))
    except Exception:
        pass
    return p


def host_of(url):
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def is_own(host, own_hosts):
    return any(host == h or host.endswith("." + h) for h in own_hosts)


def check_page_once(t, cfg):
    d = cfg["defaults"]
    ua = cfg["user_agent"]
    problems, warnings, info = [], [], {}
    r = fetch(t["url"], ua, d["timeout_seconds"])
    info["elapsed_ms"] = r["elapsed_ms"]
    info["status"] = r.get("status")
    if r["chain"]:
        info["redirects"] = r["chain"]
    if not r["ok"]:
        problems.append("request failed (%s)" % r["error"])
        return problems, warnings, info
    if r["chain"]:
        problems.append("unexpected redirect: " + " -> ".join(c["location"] for c in r["chain"]))
    status = r["status"]
    if status != 200:
        problems.append("HTTP %s" % status)
        return problems, warnings, info
    body = r["body"]
    text = body.decode("utf-8", errors="replace")
    h = r["headers"]
    if len(body) < t.get("min_bytes", 1):
        problems.append("body too small (%d bytes < %s)" % (len(body), t.get("min_bytes")))
    kind = t["kind"]
    if kind == "api":
        try:
            data = json.loads(text)
        except Exception:
            problems.append("response is not JSON")
            data = {}
        for k, v in t.get("json_expect", {}).items():
            if data.get(k) != v:
                problems.append("JSON field %s=%r, expected %r" % (k, data.get(k), v))
        for m in t.get("markers", []):
            if m not in text:
                problems.append("expected text missing: %r" % m)
        info["json"] = data
        return problems, warnings, info
    for m in t.get("markers", []):
        if m not in text:
            problems.append("expected text missing: %r" % m)
    if kind == "sitemap":
        try:
            ET.fromstring(body)
        except Exception as e:
            problems.append("sitemap is not valid XML (%s)" % e)
        return problems, warnings, info
    if "<html" not in text.lower():
        problems.append("response is not an HTML page")
    if "x-content-type-options" not in h:
        problems.append("header X-Content-Type-Options missing")
    csp = h.get("content-security-policy", "")
    if kind == "paid":
        if "frame-ancestors 'self'" not in csp:
            problems.append("paid app CSP frame-ancestors 'self' missing (got %r)" % csp)
        if h.get("x-frame-options", "").upper() != "SAMEORIGIN":
            problems.append("paid app X-Frame-Options SAMEORIGIN missing (got %r)" % h.get("x-frame-options"))
    else:
        if "frame-ancestors" not in csp:
            problems.append("header Content-Security-Policy frame-ancestors missing")
    host = host_of(t["url"])
    canon = re.search(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"', text)
    if canon:
        info["canonical"] = canon.group(1)
        if host_of(canon.group(1)).replace("www.", "") != host.replace("www.", ""):
            warnings.append("canonical points elsewhere: %s" % canon.group(1))
    if re.search(r'<meta[^>]+name="robots"[^>]+content="[^"]*noindex', text, re.I):
        warnings.append("page has noindex")
    if t.get("assets"):
        p = parse_html(body)
        assets = sorted({urllib.parse.urljoin(t["url"], u) for tag, u in p.links if tag == "asset"})
        assets = [a for a in assets if host_of(a) == host and "/cdn-cgi/" not in a]
        info["assets_checked"] = len(assets)
        if not assets:
            problems.append("no CSS/JS assets referenced (page may be broken)")
        for a in assets:
            ar = fetch(a, ua, d["timeout_seconds"])
            if not ar["ok"] or ar["status"] != 200:
                problems.append("asset failed: %s (%s)" % (a, ar.get("status") or ar.get("error")))
            elif len(ar["body"]) == 0:
                problems.append("asset empty: %s" % a)
    if r["elapsed_ms"] > d["slow_fail_ms"]:
        problems.append("very slow response %d ms" % r["elapsed_ms"])
    elif r["elapsed_ms"] > d["slow_warn_ms"]:
        warnings.append("slow response %d ms" % r["elapsed_ms"])
    return problems, warnings, info


def tls_info(host, timeout=15):
    ctx = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as s:
            cert = s.getpeercert()
    exp = dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), dt.timezone.utc)
    issuer = dict(x[0] for x in cert.get("issuer", []))
    return exp, issuer.get("organization") or issuer.get("commonName")


def check_tls_once(host, cfg):
    problems, warnings, info = [], [], {}
    try:
        socket.getaddrinfo(host, 443)
    except socket.gaierror as e:
        problems.append("DNS does not resolve (%s)" % e)
        return problems, warnings, info
    try:
        exp, issuer = tls_info(host)
    except ssl.SSLCertVerificationError as e:
        problems.append("TLS certificate invalid (%s)" % (e.verify_message or e))
        return problems, warnings, info
    except Exception as e:
        problems.append("TLS connection failed (%s: %s)" % (type(e).__name__, e))
        return problems, warnings, info
    days = (exp - now_utc()).total_seconds() / 86400
    info["cert_expires"] = exp.strftime("%Y-%m-%d")
    info["cert_days_left"] = round(days, 1)
    info["issuer"] = issuer
    if days < cfg["cert_fail_days"]:
        problems.append("TLS certificate expires in %.1f days (%s)" % (days, info["cert_expires"]))
    elif days < cfg["cert_warn_days"]:
        warnings.append("TLS certificate expires in %.1f days (%s)" % (days, info["cert_expires"]))
    return problems, warnings, info


def run_with_retries(fn, attempts, delay):
    """Run fn() up to attempts times until it reports no problems."""
    history = []
    last = None
    for i in range(attempts):
        problems, warnings, info = fn()
        history.append(problems)
        last = (problems, warnings, info)
        if not problems:
            break
        if i < attempts - 1:
            time.sleep(delay)
    problems, warnings, info = last
    info = dict(info)
    info["attempts"] = len(history)
    if not problems and len(history) > 1:
        info["recovered_after_failures"] = history[:-1]
    return problems, warnings, info


def run_uptime(cfg, simulate=False):
    d = cfg["defaults"]
    targets = list(cfg["pages"])
    if simulate:
        targets.append(cfg["simulate_failure_target"])
    results = []

    def job(t):
        problems, warnings, info = run_with_retries(lambda: check_page_once(t, cfg), d["attempts"], d["retry_delay_seconds"])
        return {"id": t["id"], "site": t["site"], "url": t["url"], "kind": t["kind"], "problems": problems, "warnings": warnings, **info}

    def tls_job(host):
        problems, warnings, info = run_with_retries(lambda: check_tls_once(host, cfg), 2, 10)
        return {"id": "tls:" + host, "site": host, "url": "https://%s/" % host, "kind": "tls", "problems": problems, "warnings": warnings, **info}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(job, t) for t in targets] + [ex.submit(tls_job, h) for h in cfg["tls_hosts"]]
        for f in futs:
            results.append(f.result())
    order = {t["id"]: i for i, t in enumerate(targets)}
    results.sort(key=lambda r: (r["kind"] == "tls", order.get(r["id"], 999), r["id"]))
    return results


TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "utm_id"}


def canonical_external(url):
    """Drop utm_* tracking parameters so the same destination is checked once."""
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return url
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in TRACKING_PARAMS]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(q), ""))


def sitemap_urls(url, ua, timeout):
    r = fetch(url, ua, timeout)
    if not r["ok"] or r["status"] != 200:
        raise RuntimeError("%s: %s" % (url, r.get("status") or r.get("error")))
    root = ET.fromstring(r["body"])
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [e.text.strip() for e in root.findall(".//s:loc", ns) if e.text]
    if root.tag.endswith("sitemapindex"):
        out = []
        for child in locs:
            out.extend(sitemap_urls(child, ua, timeout))
        return out
    return locs


class HostLimiter:
    def __init__(self, delay):
        self.delay = delay
        self.lock = threading.Lock()
        self.next_ok = {}

    def wait(self, host):
        while True:
            with self.lock:
                now = time.monotonic()
                t = self.next_ok.get(host, 0)
                if now >= t:
                    self.next_ok[host] = now + self.delay
                    return
                wait = t - now
            time.sleep(wait)


SOFT_STATUSES = {401, 403, 405, 406, 429, 999}


def check_link(url, ua, timeout, limiter, fallback_ua=None):
    host = host_of(url)
    attempts = []
    for i in range(3):
        limiter.wait(host)
        r = fetch(url, ua, timeout)
        if r["ok"] and r["status"] < 400:
            return {"url": url, "result": "ok", "status": r["status"], "final_url": r["final_url"], "attempts": i + 1}
        st = r.get("status")
        attempts.append(st if st is not None else r.get("error"))
        if r["ok"] and st in SOFT_STATUSES and i >= 1:
            return {"url": url, "result": "blocked", "status": st, "attempts": i + 1}
        if r["ok"] and st in (404, 410) and i >= 1:
            break
        time.sleep(3)
    last = attempts[-1]
    if isinstance(last, int) and last not in SOFT_STATUSES and fallback_ua and fallback_ua != ua:
        # Some sites reject browser-like clients from datacenters (e.g. HTTP 400). Confirm with the monitor UA.
        limiter.wait(host)
        r2 = fetch(url, fallback_ua, timeout)
        if r2["ok"] and r2["status"] < 400:
            return {"url": url, "result": "ok", "status": r2["status"], "final_url": r2["final_url"], "attempts": len(attempts) + 1, "note": "ok with monitor user agent"}
    if isinstance(last, int) and last in SOFT_STATUSES:
        return {"url": url, "result": "blocked", "status": last, "attempts": len(attempts)}
    if not isinstance(last, int):
        # Connection/TLS errors from a datacenter are often bot filtering; report, do not fail.
        return {"url": url, "result": "unverified", "status": last, "attempts": len(attempts)}
    if last >= 500:
        return {"url": url, "result": "unverified", "status": "HTTP %s" % last, "attempts": len(attempts)}
    return {"url": url, "result": "broken", "status": "HTTP %s" % last, "attempts": len(attempts)}


def rdap_expiry(domain):
    r = fetch("https://rdap.org/domain/" + domain, "MarginPayoutSiteMonitor/1.0", 20)
    if not r["ok"] or r["status"] != 200:
        raise RuntimeError("RDAP %s" % (r.get("status") or r.get("error")))
    data = json.loads(r["body"])
    for e in data.get("events", []):
        if e.get("eventAction") == "expiration":
            return dt.datetime.fromisoformat(e["eventDate"].replace("Z", "+00:00"))
    raise RuntimeError("no expiration event")


def run_daily(cfg):
    ua = cfg["user_agent"]
    link_ua = cfg.get("link_user_agent") or ua
    lc = cfg["link_check"]
    own = cfg["own_hosts"]
    results = []
    internal = {}
    external = {}
    fragments = {}
    variants = {}
    sitemap_pages = []
    for sm in cfg["sitemaps"]:
        try:
            urls = sitemap_urls(sm, ua, 30)
            sitemap_pages.extend(urls)
            results.append({"id": "sitemap-list:" + host_of(sm), "site": host_of(sm), "url": sm, "kind": "sitemap", "problems": [] if len(urls) >= 20 else ["only %d URLs in sitemap" % len(urls)], "warnings": [], "url_count": len(urls)})
        except Exception as e:
            results.append({"id": "sitemap-list:" + host_of(sm), "site": host_of(sm), "url": sm, "kind": "sitemap", "problems": ["sitemap unreadable: %s" % e], "warnings": []})
    sitemap_pages = sorted(set(sitemap_pages))

    for site in cfg["domains"]:
        u = "https://%s/robots.txt" % site
        r = fetch(u, ua, 20)
        probs = []
        if not r["ok"] or r["status"] != 200:
            probs.append("robots.txt %s" % (r.get("status") or r.get("error")))
        else:
            txt = r["body"].decode("utf-8", "replace")
            if re.search(r"^\s*Disallow:\s*/\s*$", txt, re.M):
                probs.append("robots.txt disallows all crawling (Disallow: /)")
            if "Sitemap:" not in txt:
                probs.append("robots.txt has no Sitemap line")
        results.append({"id": "robots:" + site, "site": site, "url": u, "kind": "robots", "problems": probs, "warnings": []})

    page_ids = {}
    limiter = HostLimiter(0.3)

    def get_page(u):
        r = None
        for i in range(3):
            limiter.wait(host_of(u))
            r = fetch(u, ua, 30)
            if r["ok"] and r["status"] == 200:
                return r
            if r["ok"] and r["status"] in (404, 410) and i >= 1:
                return r
            time.sleep(3)
        return r

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        fetched = dict(zip(sitemap_pages, ex.map(get_page, sitemap_pages)))

    broken_pages = []
    redirected_pages = []
    for u in sitemap_pages:
        r = fetched[u]
        if not (r["ok"] and r["status"] == 200):
            broken_pages.append({"url": u, "status": r.get("status") if r["ok"] else r.get("error")})
            continue
        if r["chain"]:
            redirected_pages.append({"url": u, "redirected_to": r["final_url"]})
        text = r["body"].decode("utf-8", "replace")
        p = parse_html(r["body"])
        page_ids[u.rstrip("/")] = p.ids
        base = p.base or u
        for tag, href in p.links:
            href = href.strip()
            if href.startswith(("mailto:", "tel:", "javascript:", "data:")):
                continue
            absu = urllib.parse.urljoin(base, href)
            parts = urllib.parse.urlsplit(absu)
            if parts.scheme not in ("http", "https"):
                continue
            frag = parts.fragment
            clean = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
            h = host_of(clean)
            if "/cdn-cgi/" in parts.path:
                continue
            if is_own(h, own):
                internal.setdefault(clean, set()).add(u)
                if frag:
                    fragments.setdefault(clean, set()).add(frag)
            elif tag == "a":
                key = canonical_external(clean)
                external.setdefault(key, set()).add(u)
                if key != clean:
                    variants.setdefault(key, set()).add(clean)
    results.append({"id": "sitemap-pages", "site": "all", "url": "", "kind": "internal",
                    "problems": ["%d sitemap URLs are not OK" % len(broken_pages)] if broken_pages else [],
                    "warnings": ["%d sitemap URLs redirect" % len(redirected_pages)] if redirected_pages else [],
                    "checked": len(sitemap_pages), "broken": broken_pages, "redirected": redirected_pages})

    fetched_norm = {u.rstrip("/") for u in sitemap_pages}
    extra_internal = [u for u in internal if u.rstrip("/") not in fetched_norm]
    broken_internal = []

    def get_internal(u):
        r = None
        for i in range(2):
            limiter.wait(host_of(u))
            r = fetch(u, ua, 30)
            if r["ok"] and r["status"] < 400:
                return r
            time.sleep(3)
        return r

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        ires = dict(zip(extra_internal, ex.map(get_internal, extra_internal)))
    for u in extra_internal:
        r = ires[u]
        if not (r["ok"] and r["status"] < 400):
            broken_internal.append({"url": u, "status": r.get("status") if r["ok"] else r.get("error"), "linked_from": sorted(internal[u])[:5], "linked_from_count": len(internal[u])})
        elif fragments.get(u) and r["ok"]:
            page_ids[u.rstrip("/")] = parse_html(r["body"]).ids
    results.append({"id": "internal-links", "site": "all", "url": "", "kind": "internal",
                    "problems": ["%d internal links are broken" % len(broken_internal)] if broken_internal else [],
                    "warnings": [], "checked": len(internal), "broken": broken_internal})

    bad_frags = []
    for u, frs in fragments.items():
        ids = page_ids.get(u.rstrip("/"))
        if ids is None:
            continue
        for f in frs:
            f2 = urllib.parse.unquote(f)
            if f2 and f2 not in ids and f2 != "top":
                bad_frags.append({"page": u, "fragment": f2})
    results.append({"id": "internal-anchors", "site": "all", "url": "", "kind": "internal", "problems": [],
                    "warnings": ["%d internal links point to a missing #anchor" % len(bad_frags)] if bad_frags else [],
                    "broken_anchors": bad_frags[:50]})

    ext_limiter = HostLimiter(lc["per_host_delay_seconds"])
    by_host = {}
    for u in sorted(external):
        by_host.setdefault(host_of(u), []).append(u)

    def host_batch(host):
        return [check_link(u, link_ua, lc["timeout_seconds"], ext_limiter, fallback_ua=ua) for u in by_host[host]]

    link_results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=lc["max_workers"]) as ex:
        for batch in ex.map(host_batch, sorted(by_host)):
            link_results.extend(batch)
    known = {k["url"].rstrip("/"): k for k in cfg.get("known_issues", [])}
    broken, blocked, known_found = [], [], []
    for lr in link_results:
        lr["linked_from_count"] = len(external.get(lr["url"], []))
        lr["linked_from"] = sorted(external.get(lr["url"], []))[:3]
        if variants.get(lr["url"]):
            lr["tracking_variants"] = len(variants[lr["url"]])
        if lr["result"] == "broken":
            k = known.get(lr["url"].rstrip("/"))
            if k:
                lr["known"] = k["note"]
                known_found.append(lr)
            else:
                broken.append(lr)
        elif lr["result"] in ("blocked", "unverified"):
            blocked.append(lr)
    warns = []
    if blocked:
        warns.append("%d outbound links could not be verified (bot blocking or rate limit)" % len(blocked))
    if known_found:
        warns.append("%d known issue(s) still present" % len(known_found))
    results.append({
        "id": "outbound-links", "site": "all", "url": "", "kind": "external",
        "problems": ["%d outbound links are broken" % len(broken)] if broken else [],
        "warnings": warns,
        "checked": len(link_results), "broken": broken, "blocked": blocked, "known": known_found,
    })

    for dom in cfg["domains"]:
        probs, warns, info = [], [], {}
        try:
            exp = rdap_expiry(dom)
            days = (exp - now_utc()).total_seconds() / 86400
            info = {"domain_expires": exp.strftime("%Y-%m-%d"), "domain_days_left": round(days)}
            if days < cfg["domain_fail_days"]:
                probs.append("domain expires in %.0f days (%s)" % (days, info["domain_expires"]))
            elif days < cfg["domain_warn_days"]:
                warns.append("domain expires in %.0f days (%s)" % (days, info["domain_expires"]))
        except Exception as e:
            warns.append("domain expiry lookup failed (%s)" % e)
        results.append({"id": "domain:" + dom, "site": dom, "url": "https://%s/" % dom, "kind": "domain", "problems": probs, "warnings": warns, **info})
    return results


def write_reports(mode, results, outdir, started, simulate):
    os.makedirs(outdir, exist_ok=True)
    finished = now_utc()
    failed = [r for r in results if r["problems"]]
    warned = [r for r in results if r["warnings"] and not r["problems"]]
    status = "FAIL" if failed else "OK"
    report = {
        "mode": mode, "status": status, "simulated_failure": simulate,
        "started_utc": started.isoformat(timespec="seconds"), "finished_utc": finished.isoformat(timespec="seconds"),
        "finished_jst": fmt_jst(finished),
        "counts": {"checks": len(results), "failed": len(failed), "warnings": len(warned)},
        "failures": [{"id": r["id"], "url": r["url"], "problems": r["problems"]} for r in failed],
        "results": results,
    }
    with open(os.path.join(outdir, mode + "-report.json"), "w") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)

    lines = ["## Site monitor: %s - %s" % (mode, status), "",
             "Finished: %s  |  checks: %d  |  failed: %d  |  warnings: %d" % (fmt_jst(finished), len(results), len(failed), len(warned)), ""]
    if simulate:
        lines += ["> Simulated failure target was enabled for this run (test only).", ""]
    if failed:
        lines += ["### Failures", ""]
        for r in failed:
            lines.append("- **%s** %s" % (r["id"], r["url"]))
            for p in r["problems"]:
                lines.append("  - %s" % p)
            for b in (r.get("broken") or [])[:40]:
                if isinstance(b, dict):
                    src = ""
                    if b.get("linked_from"):
                        src = " (linked from %s pages, e.g. %s)" % (b.get("linked_from_count"), ", ".join(b.get("linked_from", [])[:2]))
                    lines.append("  - %s: %s%s" % (b.get("url"), b.get("status"), src))
        lines.append("")
    if warned:
        lines += ["### Warnings (do not fail the run)", ""]
        for r in warned:
            lines.append("- **%s**: %s" % (r["id"], "; ".join(r["warnings"])))
            for b in (r.get("known") or []):
                lines.append("  - known: %s -> %s (linked from %s pages)" % (b["url"], b["status"], b["linked_from_count"]))
            for b in (r.get("blocked") or [])[:30]:
                lines.append("  - unverified: %s -> %s" % (b["url"], b["status"]))
            for b in (r.get("broken_anchors") or [])[:20]:
                lines.append("  - missing anchor: %s#%s" % (b["page"], b["fragment"]))
        lines.append("")
    lines += ["### All checks", "", "| Check | Status | HTTP | Time (ms) | Notes |", "|---|---|---|---|---|"]
    for r in results:
        st = "FAIL" if r["problems"] else ("WARN" if r["warnings"] else "OK")
        notes = "; ".join(r["problems"] + r["warnings"])
        if r.get("cert_expires"):
            notes = (notes + "; " if notes else "") + "cert until %s (%s days)" % (r["cert_expires"], r["cert_days_left"])
        if r.get("domain_expires"):
            notes = (notes + "; " if notes else "") + "domain until %s" % r["domain_expires"]
        if r.get("checked") is not None:
            notes = (notes + "; " if notes else "") + "checked %s" % r["checked"]
        if r.get("recovered_after_failures"):
            notes = (notes + "; " if notes else "") + "recovered on retry"
        ms = r.get("elapsed_ms")
        lines.append("| %s | %s | %s | %s | %s |" % (r["id"], st, r.get("status") or "", "" if ms is None else ms, notes.replace("|", "/")))
    md = "\n".join(lines) + "\n"
    with open(os.path.join(outdir, mode + "-report.md"), "w") as f:
        f.write(md)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(md)
    for r in failed:
        msg = "; ".join(r["problems"]).replace("\n", " ")
        print("::error title=%s failed::%s %s" % (r["id"], r["url"], msg))
        for b in (r.get("broken") or [])[:40]:
            if isinstance(b, dict):
                print("::error title=%s::%s -> %s" % (r["id"], b.get("url"), b.get("status")))
    for r in warned:
        print("::warning title=%s::%s" % (r["id"], "; ".join(r["warnings"])))
    print(md)
    return status


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["uptime", "daily"])
    ap.add_argument("--config", default=os.path.join(HERE, "targets.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "reports"))
    ap.add_argument("--simulate-failure", action="store_true", help="uptime only: add an unreachable test target")
    args = ap.parse_args()
    started = now_utc()
    try:
        with open(args.config) as f:
            cfg = json.load(f)
        if args.mode == "uptime":
            results = run_uptime(cfg, simulate=args.simulate_failure)
        else:
            results = run_daily(cfg)
        status = write_reports(args.mode, results, args.out, started, args.simulate_failure)
    except Exception:
        tb = traceback.format_exc()
        os.makedirs(args.out, exist_ok=True)
        md = "## Site monitor: %s - MONITOR ERROR\n\n" % args.mode + "\x60\x60\x60\n" + tb + "\n\x60\x60\x60\n"
        with open(os.path.join(args.out, args.mode + "-report.md"), "w") as f:
            f.write(md)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a") as f:
                f.write(md)
        print("::error title=monitor crashed::%s" % tb.splitlines()[-1])
        print(tb)
        return 2
    return 0 if status == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
