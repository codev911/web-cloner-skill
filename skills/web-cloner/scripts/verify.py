"""Runs in a container without a network. Opens the copy in a browser and compares it with what the live site showed.

Exit 0: no difference. 1: differences, listed in report.json."""

import argparse
import asyncio
import json
import random
import sys
import traceback
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, "/kit")
from pagekit import settle, visit
from playwright.async_api import async_playwright
from serve import Store, load, start

OUT = Path("/out")
ap = argparse.ArgumentParser()
ap.add_argument("--sample", type=int, default=0)
ap.add_argument("--workers", type=int, default=6)
ap.add_argument("--checks", action="store_true")


def local(u, base):
    """The address of a live page on the local server."""
    p = urlsplit(u)
    return base + (p.path or "/") + ("?" + p.query if p.query else "") + ("#" + p.fragment if p.fragment else "")


def differences(live, copy):
    """What differs between the measurements of the live page and the copy, in words."""
    out = []
    if abs(live["text"] - copy["text"]) > max(40, live["text"] * 0.02):
        out.append(f"text {live['text']} -> {copy['text']} characters")
    for k in ("images", "controls", "svg", "links"):
        if abs(live[k] - copy[k]) > max(2, live[k] * 0.02):
            out.append(f"{k} {live[k]} -> {copy[k]}")
    if live["color"] != copy["color"]:
        out.append(f"background or font {live['color'][:60]} -> {copy['color'][:60]}")
    if len(copy["broken"]) > len(live["broken"]):
        out.append(f"broken images {copy['broken'][:3]}")
    # Only new kinds of errors: many live sites have errors of their own.
    new = [e for e in copy["errors"] if e not in live["errors"]]
    if new:
        out.append(f"new script errors {new[:2]}")
    return out


async def main(args):
    """Compare the pages, click links, take screenshots and write report.json."""
    pages = json.loads((OUT / "pages.json").read_text())
    missing: dict[tuple, dict] = {}
    store = Store(OUT)
    server = start(OUT, 0, lambda m: missing.setdefault((m["method"], m["url"], m["body"]), m))
    base = f"http://localhost:{server.server_port}"
    report: dict[str, Any] = {"pages": 0, "different": {}, "missing": [], "needs_internet": {}, "navigation": {}}
    outside = defaultdict(set)
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1366, "height": 900})
        ctx.on(
            "requestfailed",
            lambda r: (
                outside[urlsplit(r.url).netloc].add(r.url[:200])
                if r.url.startswith("http") and not r.url.startswith(base)
                else None
            ),
        )
        boot = await ctx.new_page()
        await boot.goto(local(json.loads((OUT / "index.json").read_text())["origin"], base), wait_until="load")
        await boot.wait_for_function(
            "!!navigator.serviceWorker.controller && document.title !== 'Loading'", timeout=20000
        )
        await boot.close()
        if args.checks:
            return await own_checks(ctx, base, missing, server.RequestHandlerClass.adapters_used)
        todo = [u for u, m in pages.items() if 0 < m.get("status", 0) < 400]
        if args.sample and args.sample < len(todo):
            todo = random.Random(1).sample(todo, args.sample)
        queue, total = list(todo), len(todo)

        async def work():
            while queue:
                u = queue.pop()
                diff = []
                for _ in range(2):  # a page with a clock or an animation may differ once
                    page = await ctx.new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:200]))
                    try:
                        _, m = await visit(page, local(u, base))
                        m["errors"] = sorted(set(errors))
                        # An image that the live server does not have either is no fault of the copy.
                        m["broken"] = [
                            x for x in m["broken"] if (store.find("GET", x) or {"status": 0})["status"] < 400
                        ]
                        diff = differences(pages[u], m)
                        want = pages[u].get("goes_to")
                        if want and urlsplit(want).path.rstrip("/") != urlsplit(page.url).path.rstrip("/"):
                            diff.append(f"should go to {want}, is at {page.url}")
                    except Exception as e:
                        diff = [f"does not open: {str(e).splitlines()[0][:200]}"]
                    finally:
                        await page.close()
                    if not diff:
                        break
                if diff:
                    report["different"][u] = diff
                report["pages"] += 1
                if report["pages"] % 50 == 0:
                    print(
                        f"  {report['pages']}/{total} pages, {len(report['different'])} different, {len(missing)} missing",
                        flush=True,
                    )

        await asyncio.gather(*(work() for _ in range(args.workers)))
        await navigation(ctx, base, pages, todo, report)
        await shots(ctx, base, todo)
        await b.close()
    report["missing"] = sorted(missing.values(), key=lambda m: m["url"])
    report["needs_internet"] = {h: sorted(x)[:3] for h, x in outside.items()}
    (OUT / "report.json").write_text(json.dumps(report, indent=1))
    same = report["pages"] - len(report["different"])
    print(
        f"verify: {same} of {report['pages']} pages match the live site, {len(missing)} requests had no recording, "
        f"{sum(v == 'ok' for v in report['navigation'].values())} of {len(report['navigation'])} clicks on links worked"
    )
    for u, d in list(report["different"].items())[:12]:
        print("  different:", u, "|", "; ".join(d)[:300])
    for m in report["missing"][:12]:
        print("  missing:", m["method"], m["url"][:160], "| on", m["page"][-80:])
    for u, v in report["navigation"].items():
        if v != "ok":
            print("  click:", u, v)
    if outside:
        print("  needs the internet:", ", ".join(outside))
    bad = report["different"] or missing or any(v != "ok" for v in report["navigation"].values())
    return 1 if bad else 0


async def navigation(ctx, base, pages, todo, report):
    """Click a real link on some pages: this runs the site's own router, which opening an address does not."""
    known = {urlsplit(u).path.rstrip("/"): m for u, m in pages.items() if 0 < m.get("status", 0) < 400}
    for u in random.Random(2).sample(todo, min(12, len(todo))):
        page = await ctx.new_page()
        try:
            await page.goto(local(u, base), wait_until="load")
            await settle(page, 4000)
            here = urlsplit(page.url).path.rstrip("/")
            for a in await page.query_selector_all("a[href]:not([target=_blank]):not([href*='#'])"):
                href = await a.evaluate("(e) => new URL(e.href, location.href).pathname")
                to = known.get(href.rstrip("/"))
                if not to or href.rstrip("/") == here or not await a.is_visible():
                    continue
                try:
                    await a.click(timeout=2500)
                except Exception:
                    continue
                await page.wait_for_timeout(700)
                await settle(page, 4000)
                end = to.get("goes_to", href)
                at, text = urlsplit(page.url).path.rstrip("/"), await page.evaluate("document.body.innerText.length")
                good = at in (href.rstrip("/"), urlsplit(end).path.rstrip("/")) and text > to["text"] * 0.6
                report["navigation"][f"{u} -> {href}"] = (
                    "ok" if good else f"is at {at}, {text} characters, expected {to['text']}"
                )
                break
        except Exception as e:
            report["navigation"][u] = str(e).splitlines()[0][:200]
        finally:
            await page.close()


async def shots(ctx, base, todo):
    """Take light and dark screenshots of the first three pages."""
    (OUT / "screenshots").mkdir(exist_ok=True)
    for scheme in ("light", "dark"):
        for i, u in enumerate(todo[:3]):
            page = await ctx.new_page()
            try:
                await page.emulate_media(color_scheme=scheme)
                await page.goto(local(u, base), wait_until="load")
                await settle(page, 4000)
                await page.wait_for_timeout(1500)
                await page.screenshot(path=str(OUT / f"screenshots/{i + 1}-{scheme}.png"))
            except Exception as e:
                print("  no screenshot:", u, str(e).splitlines()[0][:120])
            finally:
                await page.close()


async def own_checks(ctx, base, missing, used):
    """Run checks.py of this copy and write test-report.json."""
    mod = load(OUT / "checks.py")
    page = await ctx.new_page()
    page.set_default_timeout(9000)
    failed = []

    async def check(name, step):
        try:
            print("ok  ", name, await step() or "", flush=True)
        except Exception as e:
            failed.append(name)
            print("FAIL", name, (str(e) or traceback.format_exc()).splitlines()[0][:250], flush=True)
            await page.screenshot(path=str(OUT / f"screenshots/fail-{len(failed)}.png"))

    (OUT / "screenshots").mkdir(exist_ok=True)
    page.base = base
    await mod.run(page, check)
    for m in missing.values():
        print("no recording:", m["method"], m["url"][:160], m["body"][:200])
    (OUT / "test-report.json").write_text(
        json.dumps({"failed": failed, "missing": list(missing.values()), "adapters_used": sorted(used)}, indent=1)
    )
    return 1 if failed or missing else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(ap.parse_args())))
