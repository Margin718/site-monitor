#!/usr/bin/env python3
"""Browser checks for the 5 sites: key calculators compute expected results, and
purchase buttons point to live Stripe Payment Links.

Why purchase links are not opened by default:
  Every request that loads a Payment Link page (even plain HTTP GET/HEAD, and every
  browser visit) makes Stripe create a real Checkout Session. That session expires
  unpaid after 24h and shows up as an "abandoned checkout", which pollutes the sales
  data. So the scheduled check verifies:
    1. the button exists, is visible, and links to the expected https://buy.stripe.com/... URL
    2. the button text shows the expected price
    3. the Payment Link exists on Stripe, via the public endpoint the checkout page itself
       calls (merchant-ui-api.stripe.com/payment-links/<id>). This does NOT create a session.
       An unknown link returns 404; a live one returns its plink_ id.
  --render-checkout additionally opens each Payment Link in the browser and checks the
  product name, USD amount and card form. Use it only manually (it creates sessions).

Exit code 0 = all OK, 1 = at least one check failed after retries, 2 = checker itself broke.
"""
import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
JST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def norm(s):
    s = (s or "").replace("\u00a0", " ").replace("\u2212", "−")
    return re.sub(r"\s+", " ", s).strip()


class InfraError(Exception):
    """Network / timeout problems: retried."""


class CheckFailed(Exception):
    """The page loaded but the result is wrong: retried too (could be a transient render issue)."""


async def read_text(page, sel):
    loc = page.locator(sel)
    n = await loc.count()
    if n == 0:
        raise CheckFailed("element not found: %s" % sel)
    return norm(await loc.first.inner_text())


def compare(exp, actual, count=None):
    label = exp.get("label") or exp["sel"]
    actual = norm(actual)
    if "count" in exp:
        if count != exp["count"]:
            return "%s: expected %d rows, found %s" % (label, exp["count"], count)
        return None
    if "text" in exp and actual != norm(exp["text"]):
        return "%s: expected '%s', shown '%s'" % (label, exp["text"], actual)
    if "contains" in exp and norm(exp["contains"]) not in actual:
        return "%s: expected to contain '%s', shown '%s'" % (label, exp["contains"], actual[:160])
    for c in exp.get("contains_all", []):
        if norm(c) not in actual:
            return "%s: expected to contain '%s', shown '%s'" % (label, c, actual[:200])
    return None


async def run_scenario(browser, calc, sc, cfg, block_stripe=True):
    ctx = await browser.new_context(user_agent=UA, locale="en-US", viewport={"width": 1366, "height": 900})
    page = await ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    try:
        try:
            resp = await page.goto(calc["url"], wait_until="load", timeout=cfg["navigation_timeout_ms"])
        except Exception as e:
            raise InfraError("page did not load: %s" % str(e).splitlines()[0][:200])
        if resp is None or resp.status >= 400:
            raise InfraError("HTTP %s" % (resp.status if resp else "no response"))
        await page.wait_for_timeout(cfg["settle_ms"])
        problems = []
        for st in sc.get("steps", []):
            try:
                if "fill" in st:
                    loc = page.locator(st["fill"]).first
                    await loc.fill(str(st["value"]), timeout=10000)
                    await loc.dispatch_event("input")
                    await loc.dispatch_event("change")
                    await loc.blur()
                elif "select" in st:
                    await page.locator(st["select"]).first.select_option(st["value"], timeout=10000)
                elif "range" in st:
                    loc = page.locator(st["range"]).first
                    await loc.fill(str(st["value"]), timeout=10000)
                await page.wait_for_timeout(800)
            except Exception as e:
                raise CheckFailed("could not set %s: %s" % (st.get("fill") or st.get("select") or st.get("range"), str(e).splitlines()[0][:160]))
        for exp in sc["expect"]:
            try:
                if "count" in exp:
                    cnt = await page.locator(exp["sel"]).count()
                    p = compare(exp, "", cnt)
                else:
                    p = compare(exp, await read_text(page, exp["sel"]))
            except CheckFailed as e:
                p = str(e)
            if p:
                problems.append(p)
        if problems and errors:
            problems.append("JavaScript errors on page: " + " / ".join(errors[:3]))
        if problems:
            raise CheckFailed("; ".join(problems))
        return {"js_errors": errors[:3]}
    finally:
        await ctx.close()


def api_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Origin": "https://buy.stripe.com", "Referer": "https://buy.stripe.com/", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace") if e.fp else ""
    except Exception as e:
        raise InfraError("payment link lookup failed: %s" % str(e)[:160])


async def check_purchase_page(browser, pp, cfg):
    ctx = await browser.new_context(user_agent=UA, locale="en-US", viewport={"width": 1366, "height": 900})
    page = await ctx.new_page()
    results = []
    try:
        try:
            resp = await page.goto(pp["url"], wait_until="load", timeout=cfg["navigation_timeout_ms"])
        except Exception as e:
            raise InfraError("page did not load: %s" % str(e).splitlines()[0][:200])
        if resp is None or resp.status >= 400:
            raise InfraError("HTTP %s" % (resp.status if resp else "no response"))
        await page.wait_for_timeout(cfg["settle_ms"])
        found = await page.evaluate("() => [...document.querySelectorAll('a[href*=\"buy.stripe.com\"], a[href*=\"checkout.stripe.com\"]')].map(a => a.href)")
        expected_hrefs = {b["href"] for b in pp["buttons"]}
        page_problems = []
        extra = sorted(set(found) - expected_hrefs)
        if extra:
            page_problems.append("unexpected Stripe link(s) on page: " + ", ".join(extra))
        for b in pp["buttons"]:
            probs = []
            loc = page.locator(b["sel"])
            n = await loc.count()
            if n == 0:
                probs.append("button not found: %s" % b["sel"])
            else:
                el = loc.first
                href = await el.get_attribute("href")
                text = norm(await el.inner_text())
                if href != b["href"]:
                    probs.append("button %s links to %s, expected %s" % (b["sel"], href, b["href"]))
                if not await el.is_visible():
                    probs.append("button %s is not visible" % b["sel"])
                if norm(b["text_contains"]) not in text:
                    probs.append("button %s text '%s' does not show %s" % (b["sel"], text, b["text_contains"]))
                if href == b["href"]:
                    link_id = href.rstrip("/").split("/")[-1]
                    status, body = api_get(cfg["payment_link_api"] + link_id)
                    if status == 404:
                        probs.append("Stripe says Payment Link %s does not exist (404) - link deactivated or wrong" % link_id)
                    elif status != 200:
                        raise InfraError("payment link lookup HTTP %s for %s" % (status, link_id))
                    else:
                        try:
                            data = json.loads(body)
                        except Exception:
                            raise InfraError("payment link lookup returned non-JSON for %s" % link_id)
                        if data.get("id") != b["payment_link_id"]:
                            probs.append("Payment Link %s resolved to %s, expected %s" % (link_id, data.get("id"), b["payment_link_id"]))
            results.append({"button": b["sel"], "href": b["href"], "problems": probs})
        return results, page_problems
    finally:
        await ctx.close()


async def render_checkout(browser, b, cfg):
    """Opens the Payment Link in a browser. Creates a real unpaid Checkout Session."""
    ctx = await browser.new_context(user_agent=UA, locale="en-US", viewport={"width": 1366, "height": 1000})
    page = await ctx.new_page()
    try:
        try:
            resp = await page.goto(b["href"], wait_until="domcontentloaded", timeout=cfg["navigation_timeout_ms"])
        except Exception as e:
            raise InfraError("checkout did not load: %s" % str(e).splitlines()[0][:200])
        if resp is None or resp.status >= 400:
            raise CheckFailed("Payment Link page HTTP %s" % (resp.status if resp else "no response"))
        try:
            await page.get_by_text(b["product"]).first.wait_for(timeout=25000)
        except Exception:
            body = norm(await page.inner_text("body"))
            raise CheckFailed("checkout page does not show product '%s'. Page text: %s" % (b["product"], body[:200]))
        # Adaptive Pricing may show local currency; switch to USD if a USD option exists.
        usd = page.get_by_role("button", name="USD")
        if await usd.count():
            try:
                await usd.first.click(timeout=5000)
                await page.wait_for_timeout(1500)
            except Exception:
                pass
        body = norm(await page.inner_text("body"))
        probs = []
        host = page.url.split("/")[2]
        if host not in ("buy.stripe.com", "checkout.stripe.com"):
            probs.append("ended on unexpected host %s" % host)
        if b["amount_usd"] not in body:
            probs.append("USD amount %s not shown on checkout" % b["amount_usd"])
        if "Card information" not in body and "Card number" not in body:
            probs.append("card form not shown")
        if probs:
            raise CheckFailed("; ".join(probs))
        return {}
    finally:
        await ctx.close()


async def with_retries(fn, attempts, delay, label):
    last = None
    for i in range(attempts):
        try:
            info = await fn()
            return {"ok": True, "attempts": i + 1, "problems": [], "info": info}
        except (CheckFailed, InfraError) as e:
            last = ("check" if isinstance(e, CheckFailed) else "infra", str(e))
        except Exception as e:
            last = ("infra", "unexpected error: %s" % str(e).splitlines()[0][:200])
        if i < attempts - 1:
            await asyncio.sleep(delay)
    return {"ok": False, "attempts": attempts, "problems": [last[1]], "kind": last[0]}


async def main_async(args):
    from playwright.async_api import async_playwright
    cfg = json.load(open(args.config, encoding="utf-8"))
    attempts = 1 if args.no_retry else cfg.get("attempts", 3)
    delay = cfg.get("retry_delay_seconds", 20)
    only = set(args.only.split(",")) if args.only else None
    results = []
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        if args.simulate_failure:
            cfg["calculators"].append({
                "id": "simulated-failure", "site": "simulated", "url": "https://marginpayout.com/etsy-fee-calculator",
                "scenarios": [{"name": "wrong expected value on purpose", "steps": [],
                               "expect": [{"sel": ".calc-results .stat--hero strong", "text": "$0.01", "label": "Profit"}]}]})
        for calc in cfg["calculators"]:
            if only and calc["id"] not in only:
                continue
            for sc in calc["scenarios"]:
                r = await with_retries(lambda c=calc, s=sc: run_scenario(browser, c, s, cfg), attempts, delay, calc["id"])
                r.update({"id": calc["id"], "site": calc["site"], "url": calc["url"], "kind": "calculator", "scenario": sc["name"]})
                results.append(r)
                print("%s %s [%s] %s" % ("OK  " if r["ok"] else "FAIL", calc["id"], sc["name"], "; ".join(r["problems"])), flush=True)
        for pp in cfg["purchase_pages"]:
            if only and pp["id"] not in only:
                continue
            holder = {}
            async def run(pp=pp):
                res, page_probs = await check_purchase_page(browser, pp, cfg)
                holder["res"] = res
                bad = [x for b in res for x in b["problems"]] + page_probs
                if bad:
                    raise CheckFailed("; ".join(bad))
                return {}
            r = await with_retries(run, attempts, delay, pp["id"])
            r.update({"id": pp["id"], "site": pp["site"], "url": pp["url"], "kind": "purchase-buttons", "scenario": "%d buttons" % len(pp["buttons"]), "buttons": holder.get("res")})
            results.append(r)
            print("%s %s %s" % ("OK  " if r["ok"] else "FAIL", pp["id"], "; ".join(r["problems"])), flush=True)
            if args.render_checkout:
                for b in pp["buttons"]:
                    rr = await with_retries(lambda b=b: render_checkout(browser, b, cfg), attempts, delay, b["href"])
                    rr.update({"id": pp["id"] + ":render", "site": pp["site"], "url": b["href"], "kind": "checkout-render", "scenario": b["product"] + " " + b["amount_usd"]})
                    results.append(rr)
                    print("%s %s render %s %s" % ("OK  " if rr["ok"] else "FAIL", pp["id"], b["href"], "; ".join(rr["problems"])), flush=True)
        await browser.close()
    return results


def write_reports(results, out, started):
    os.makedirs(out, exist_ok=True)
    fails = [r for r in results if not r["ok"]]
    summary = {
        "started_jst": started,
        "finished_jst": datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S JST"),
        "total": len(results),
        "failed": len(fails),
        "failures": [{"id": r["id"], "url": r["url"], "scenario": r["scenario"], "problems": r["problems"]} for r in fails],
        "results": results,
    }
    with open(os.path.join(out, "browser-report.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    lines = ["# Browser check (calculators + purchase buttons)", "",
             "- Started: %s" % started, "- Checks: %d, failed: %d" % (len(results), len(fails)), ""]
    if fails:
        lines += ["## Failures", ""]
        for r in fails:
            lines.append("- **%s** (%s) %s — %s" % (r["id"], r["scenario"], r["url"], "; ".join(r["problems"])))
        lines.append("")
    lines += ["## All checks", "", "| Result | Check | Scenario | Attempts |", "|---|---|---|---|"]
    for r in results:
        lines.append("| %s | %s | %s | %d |" % ("OK" if r["ok"] else "FAIL", r["id"], r["scenario"], r["attempts"]))
    with open(os.path.join(out, "browser-report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    step = os.environ.get("GITHUB_STEP_SUMMARY")
    if step:
        with open(step, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    for r in fails:
        print("::error title=%s::%s - %s" % (r["id"], r["scenario"], "; ".join(r["problems"])))
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "browser_targets.json"))
    ap.add_argument("--out", default="reports")
    ap.add_argument("--only", help="comma-separated check ids")
    ap.add_argument("--simulate-failure", action="store_true")
    ap.add_argument("--render-checkout", action="store_true", help="open each Payment Link in a browser (creates real unpaid Checkout Sessions)")
    ap.add_argument("--no-retry", action="store_true")
    args = ap.parse_args()
    started = datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S JST")
    try:
        results = asyncio.run(main_async(args))
    except Exception as e:
        print("::error title=browser-check::checker crashed: %s" % e)
        return 2
    if not results:
        print("::error title=browser-check::no checks ran")
        return 2
    fails = write_reports(results, args.out, started)
    print("checks: %d, failed: %d" % (len(results), len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
