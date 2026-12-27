"""What record.py and verify.py do to a page in the same way, so that their numbers can be compared."""

MEASURE = """() => ({
  title: document.title,
  text: document.body ? document.body.innerText.length : 0,
  images: document.images.length,
  broken: [...document.images].filter((i) => i.complete && !i.naturalWidth && i.currentSrc && i.checkVisibility()).map((i) => i.currentSrc).slice(0, 20),
  controls: document.querySelectorAll('button,input,select,textarea,[role=button],[role=tab]').length,
  svg: document.querySelectorAll('svg').length,
  links: document.querySelectorAll('a[href]').length,
  color: document.body ? getComputedStyle(document.body).backgroundColor + getComputedStyle(document.body).fontFamily : '',
  sheets: [...document.styleSheets].length,
})"""

SCROLL = """async () => {
  const box = [document.scrollingElement, ...document.querySelectorAll('main,[role=main]')].filter(Boolean).sort((a, b) => b.scrollHeight - a.scrollHeight)[0];
  if (!box) return 0;
  for (let y = box.scrollTop; y < Math.min(box.scrollHeight, 200000); y += 700) { box.scrollTo(0, y); await new Promise((r) => setTimeout(r, 40)); }
  box.scrollTo(0, box.scrollHeight);
  return box.scrollHeight;
}"""
TOP = "() => [document.scrollingElement, ...document.querySelectorAll('main,[role=main]')].forEach((b) => b && b.scrollTo(0, 0))"


async def settle(page, ms=6000):
    """Wait until the page asks for nothing more, but not longer than ms."""
    try:
        await page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:
        pass  # pages that poll never become idle


async def visit(page, url):
    """Open, load lazy parts, measure. Returns (response, measurements)."""
    res = await page.goto(url, wait_until="load", timeout=45000)
    await settle(page)
    for _ in range(2):
        try:
            height = -1
            for _ in range(40):  # a list that grows at its end: go on until it stops
                before, height = height, await page.evaluate(SCROLL)
                await settle(page, 3000)
                await page.wait_for_timeout(300)
                if height == before:
                    break
            await page.evaluate(TOP)
            await page.wait_for_timeout(200)
            return res, await page.evaluate(MEASURE)
        except Exception:  # the page went to another address while it was read
            await page.wait_for_timeout(1000)
            await settle(page)
    return res, await page.evaluate(MEASURE)
