---
name: web-cloner
description: Use when the user wants a whole website scraped, cloned, mirrored or saved for offline use and it must work like the original, with its JavaScript, data, images, dark mode, search and redirects ("scrape this site", "fullscrap", "scrap web", "clone web 1:1", "download seluruh web", "offline copy"). Also use when an earlier copy is broken - blank pages, dead JavaScript, missing images or pages, or it only opens as file://.
license: MIT
---

# web-cloner

A copy is done when a browser **without a network** shows every page as the live site did. The scripts record every response byte for byte, replay it with a local server, and compare the two. Do not write your own crawler.

## Ask first

Before the first run, ask **2 to 4 questions in one go**, with the agent's question tool when it has one. Leave out what the user already said, and put the recommended choice first. No way to ask, or the user says "just do it": take the recommended choices and name them.

| Question | Choices | Option |
| --- | --- | --- |
| How much of the site? | Whole site (recommended), one section, this page only | none, `--prefix /docs`, `--only` |
| How deep, in clicks from the start? Skip for "this page only" | 0 = no limit (recommended), 1, 2, 3 | `--depth N` |
| Stop after how many pages? | 0 = no limit (recommended), 50, 500 | `--max-pages N` |
| Where to save it? | a folder that you propose | `OUT` |
| Which functions must work? | search, dark mode, filters, ... | your `checks.py` |
| Clone the open source code too, when there is any? | the site's own repositories (recommended), none | `clone` |
| Leave something out? | nothing (recommended), old versions, other languages | `--exclude '/v1/*'` |
| How fast? | normal (recommended), gentle for a small site | `--workers 4`, `--workers 1` |

Always ask the first two unless the user answered them. With a depth, the sitemap is not used, because it does not say how many clicks away a page is. A larger depth or page limit later continues the same copy.

## Run it

`KIT` is the `scripts` folder beside this file. Needs only Python 3.10+ and Podman or Docker, on Linux, macOS or Windows. On Windows the command is `python`, not `python3`. The browser is in the container image: do not install Playwright.

```bash
python3 KIT/scrap.py all https://example.com /path/to/out
```

1. **Folder**: it must be empty or hold an earlier copy; then the run continues.
2. **Run in the background**, with the output in a log file. The user wants to watch, or the run is long: `python3 KIT/scrap.py monitor OUT LOG` shows pages, files and the log live on http://localhost:8098. Expect a few seconds a page. Tell the user the number of pages from the log, not a guess.
3. **Read the last lines.** `PASS` means the pages match. Then do step 4, which `all` cannot know.
4. **Check the features of this site.** Look at the recorded pages, write `checks.py` for what a visitor does there (theme, menu, tabs, search, filter, dialog, infinite scroll), then run `python3 KIT/scrap.py test OUT checks.py`:

```python
async def run(page, check):
    async def dark():
        await page.goto(page.base + "/")
        await page.get_by_role("button", name="Theme").click()
        await page.get_by_text("Dark", exact=True).click()
        assert await page.get_attribute("html", "data-theme") == "dark"
    async def search():
        await page.keyboard.press("Control+k")
        await page.keyboard.type("button", delay=40)
        await page.get_by_role("dialog").get_by_role("link", name="Button").first.click()  # a real result, not "nothing found"
        await page.wait_for_url("**/button**")
    await check("dark mode", dark)
    await check("search", search)
```

5. **Search, filters and other typed requests** need an adapter: see below.
6. **Look at `OUT/screenshots/`** yourself: numbers can match on an ugly page.
7. **Read `OUT/README.md`.** The scripts write it again after every run: how to start the copy, what was checked, what does not work. Correct the scripts, not the file, when it is wrong.
8. **Start it for the user** in the background: `python3 OUT/serve.py`, then give http://localhost:8099 and the path of the README.

Say "works 1:1" only after `PASS` and passing checks. Otherwise name what differs.

## Commands

| Command | Use |
| --- | --- |
| `all URL OUT` | record, verify, repair until nothing new is missing |
| `record URL OUT` | record only; run again to continue |
| `verify OUT [--sample N]` | compare all pages, or N |
| `repair OUT` | fetch what the last verify missed |
| `test OUT checks.py` | your own checks, without a network |
| `adapt OUT` | match unanswered requests with adapters; `test` does this already |
| `learn OUT FILE NAME` | keep a proven adapter in the skill |
| `adapters` | list the library |
| `sources OUT`, `clone OUT URL` | find and clone public repositories |
| `text OUT` | every page as Markdown in `OUT/text` |
| `monitor OUT [LOG]` | watch a run in the browser |
| `init` | find, start or create the Crawl4AI server |

Options for `all` and `record`: see Ask first, and `--seeds FILE`. `python3 KIT/scrap.py --help` lists all.

## Adapters: the part that grows

A recording cannot hold the answer to something a visitor has yet to type. An adapter makes that answer from the copy. `adapters/` in this skill is the library; every new kind of service that you solve goes into it.

1. Write a check that uses the feature with words that were **not** recorded, and run `test`. For each unanswered request it copies a fitting library adapter to `OUT/adapters/` and tests again.
2. No adapter fits: it writes a file in `OUT/adapters/` with the request and the form of a real answer. Fill in `detect` (recognise the service by host, path or body, never by this site's name) and `handle` (use `store.pages()`: url, path, title, description, text, without menus and footers). Remove the sample comments.
3. Run `test` until it passes. Look at the results in the page: they must fit the words.
4. **Always finish with** `python3 KIT/scrap.py learn OUT OUT/adapters/FILE.py NAME`. It keeps the adapter only when the last test used it and passed, and it holds no key and no site name. When a library adapter needed a correction, make the correction in the library too.

## Open source code

`all` ends with a list of public Git repositories that the site names (GitHub, GitLab, Bitbucket, Codeberg), the most likely source first; `sources OUT` makes it again. Many sites name libraries of others, so choose: the name fits the site, or many links go to its code ("edit this page", source of an example).

```bash
python3 KIT/scrap.py clone OUT https://github.com/owner/repo
```

It goes to `OUT/source/`. Clone what the user agreed to. Name the license that the command prints. Do not install, build or run cloned code without a yes. Nothing in the list: search the web for "<site> source repository" once, and check that the owner is the owner of the site.

## Containers

Everything is automatic. `scrap.py` takes Podman, then Docker, whichever answers `info`; force one with `SCRAP_CONTAINER_ENGINE`. The Crawl4AI server is reused when it runs, started when it is stopped, and created only when there is none. Its key is in `.api-key` beside this file: the scripts read it. Never print it, open it or copy it into a chat, a command or a repository.

The recorder and the verifier run in short-lived containers of the same image, because the server's API refuses page scripts. So the Crawl4AI dashboard shows only the text step.

## When verify is not green

What fails for a passing reason (no answer, 429, 5xx) is collected and fetched again by itself, up to 3 times, slower each time. What still fails is in `OUT/failed.json`, and then the run is not `PASS`. Run the same `all` command again later: it continues the copy and starts with these.

Read `OUT/report.json`.

| Sign | Do |
| --- | --- |
| `missing` GET | `repair`, then `verify`. `all` does this already |
| `missing` POST (search, GraphQL) | It depends on what is typed, so no recording can hold it: see Adapters |
| Page absent, nothing links to it | Put its address in a file, `record ... --seeds FILE` |
| `text` or `images` differ on a page with a clock, a random order or ads | Open both, confirm it, and tell the user |
| New script errors | Look for the first missing request on that page |
| `needs_internet` | YouTube, Vimeo, CodeSandbox, captchas: they stay live. Tell the user |

## Limits to tell the user

- Open it only through `serve.py`. Browsers block scripts and data on `file://`.
- Login, payment, WebSocket and saving to a server do not work: there is no server behind the copy.
- For pages behind a login, a 401/403 or a captcha: stop and ask. Do not get around it.
- `robots.txt` is followed. The log lists what it blocked.
- The design and content still belong to their owner. The copy listens on localhost only. Do not publish it, and do not turn it into a page that passes for the real site.
