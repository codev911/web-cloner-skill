# How it works

```text
live site ── record.py ──> OUT/ ── serve.py ──> browser
             (container)    │      (your computer)
                            └── verify.py: opens the copy without a network
                                and compares it with what the live site showed
```

`scrap.py all` runs these steps:

1. **Engine:** finds Podman or Docker, and finds, starts or creates the Crawl4AI server.
2. **Record:** opens each page in a real browser and stores every response, also those of other hosts.
3. **Verify and repair:** opens each page of the copy without a network. Requests without a recording are fetched and it checks again, up to 4 times.
4. **Finish:** makes Markdown from the pages, lists source repositories and writes a README into the copy.

## Scripts

All are in `skills/web-cloner/scripts/`.

| File | Runs in | Task |
| --- | --- | --- |
| `scrap.py` | your computer | command line; starts all other parts |
| `server.py` | your computer | the Crawl4AI server and its API key |
| `record.py` | container, online | crawl, store, try again, find files that no page asked for |
| `verify.py` | container, no network | compare, click links, take screenshots, run your own `checks.py` |
| `pagekit.py` | container | open and measure a page, the same way for both scripts above |
| `serve.py` | your computer and the container | replay the copy |
| `adapters.py` | your computer | find, create and keep adapters |
| `sources.py` | your computer | find and clone the repositories that a site names |
| `monitor.py` | your computer | web page that shows a running recording |
| `selftest.py` | container, no network | test the recorder on a small built-in site |

## A copy

| Path in `OUT/` | Content |
| --- | --- |
| `index.json` | every stored request: status, type, and file or redirect |
| `files/` | the bytes of the responses, unchanged |
| `pages.json` | the pages, with what was measured on the live site |
| `rendered/`, `text/` | each page as HTML after its JavaScript ran, and as Markdown |
| `state.json`, `failed.json` | where to continue, and what still fails |
| `report.json`, `test-report.json` | the last result of verify, and of your own checks |
| `adapters/` | the adapters that this copy uses |
| `serve.py`, `README.md` | how to open it |

## How the replay stays the same as the site

- Files are sent as they were recorded. Only pages get one extra script, the shim.
- A **service worker** sends requests for other hosts to `/_ext/<host>/...` on the local server, so the code of the site does not change and nothing reaches the internet.
- The **shim** keeps links, frames and new windows of the site inside the copy, and turns off beacons and live connections.
- A request is found by its address. Parameters that change each time, such as `_` or `utm_source`, are ignored. For a request with a body, the body counts too.
- Next.js asks for page data with the header `RSC`. The copy answers 404, so that its router opens the full recorded page.
- When nothing was recorded, the adapters are asked. After that the answer is 404, and `verify.py` reports it.
