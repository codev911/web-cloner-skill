# web-cloner-skill

An agent skill that copies a website so that it **works offline like the original**: its own JavaScript, data, images, fonts, dark mode, redirects and search.

It records every response in a real browser, replays them with a small local server, then opens each page without a network and compares it with the live site.

> **Beta.** Commands and the format of a copy can still change before 1.0.

## Install

```bash
npx skills add codev911/web-cloner-skill
```

For all your projects, or for chosen agents:

```bash
npx skills add codev911/web-cloner-skill -g
npx skills add codev911/web-cloner-skill -g -a claude-code -a codex -a opencode
```

This installs the newest state of `main`. For one fixed version, add its tag:

```bash
npx skills add codev911/web-cloner-skill@v0.2.1 -g
```

Update it later with `npx skills update web-cloner`. An update can replace adapters that the skill learned on your computer: copy your own files from its `adapters/` folder first.

### You need

- Python 3.10 or newer. No packages.
- [Podman](https://podman.io) or [Docker](https://www.docker.com), running.
- About 6 GB of disk for the [Crawl4AI](https://github.com/unclecode/crawl4ai) image, downloaded on first use. The browser is inside it.
- Git, only to clone the source repositories that a site points to.

| System | Notes |
| --- | --- |
| Linux | Podman works without root |
| macOS | Give the Podman or Docker machine at least 6 GB of memory: `podman machine set --memory 6144` |
| Windows | Use `python` in place of `python3`. Docker Desktop or Podman Desktop with WSL 2 |

## Use

Ask your agent:

> scrape https://example.com so that it works offline

It asks how much of the site, how deep (0 = no limit) and where to save. Then it finds or creates the container, records, retries what failed, checks the copy and writes a README into it.

Without an agent, from the folder of the skill:

```bash
python3 scripts/scrap.py all https://example.com ./copy --depth 2
python3 scripts/scrap.py monitor ./copy     # watch a run on http://localhost:8098
python3 ./copy/serve.py                     # open the copy on http://localhost:8099
python3 scripts/scrap.py --help
```

## Adapters

A recording cannot answer a search for words nobody typed. An adapter makes that answer from the copied pages. Algolia is included. For another service the skill writes a file to fill in, tests it, and keeps it for the next site.

## Versions

Tags follow [semantic versioning](https://semver.org). To release: change `VERSION` in `skills/web-cloner/scripts/scrap.py` and `version` in `.claude-plugin/plugin.json`, push it to `main`, then push the tag:

```bash
git tag v0.2.2 && git push origin v0.2.2
```

GitHub tests it on Linux, macOS and Windows, and publishes the release only when all pass and the tag fits both.

Up to 0.1.0 the skill was called `scrap-web`. After installing `web-cloner`, remove the old one with `npx skills remove scrap-web`.

## Limits

- Login, payment, live connections and saving data do not work in a copy.
- It stops at logins and captchas, and follows `robots.txt`.
- Not every site reaches a full match. The report names what differs.
- The full run is tested on Linux with Podman. The scripts without the container are tested on Linux, macOS and Windows.

The key of the local Crawl4AI server is made on your computer and stays in `.api-key` in the folder of the skill. Do not commit that file.

Copied content belongs to its owner. Use a copy locally, and do not publish it.

## Credits

This product includes software developed by UncleCode (https://x.com/unclecode) as part of the Crawl4AI project (https://github.com/unclecode/crawl4ai).

The skill uses the official Crawl4AI container image, `docker.io/unclecode/crawl4ai`, unchanged: its server turns pages into Markdown, and the browser and [Playwright](https://playwright.dev) inside it record and check the pages. The image is downloaded from its publisher and is not part of this repository. Crawl4AI has its own [license](https://github.com/unclecode/crawl4ai/blob/main/LICENSE): Apache 2.0 with an attribution requirement.

## Contributing

Issues and pull requests are welcome. Please follow the [code of conduct](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE). It covers this skill, not the websites that you copy with it.
