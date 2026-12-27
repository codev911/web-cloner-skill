# Contributing

Please follow the [code of conduct](CODE_OF_CONDUCT.md). How the parts work together is in [docs/architecture.md](docs/architecture.md).

## Set up

You need Git and [uv](https://docs.astral.sh/uv). The skill itself uses only the Python standard library; ruff and mypy are for development.

```bash
git clone https://github.com/codev911/web-cloner-skill.git
cd web-cloner-skill
git config core.hooksPath .githooks   # turns on the hooks, for this clone only
```

| Hook | Runs |
| --- | --- |
| `pre-commit` | format check, lint, types |
| `pre-push` | unit tests |

## Commands

```bash
uv run ruff format                                 # format
uv run ruff check --fix                            # lint
uv run mypy                                        # types
uv run python -m unittest discover -s tests -b     # unit tests, no browser or container needed
python3 skills/web-cloner/scripts/scrap.py selftest ./empty-folder   # the recorder, in a container
```

GitHub runs the same checks for each pull request, with the unit tests on Linux, macOS and Windows. It does not run `selftest`, because the image is large: run it yourself after a change in `record.py`, `verify.py` or `pagekit.py`.

## Rules for the code

- Python 3.10 or newer, and no packages in `skills/`: people run the skill without installing anything.
- `serve.py` is copied into every copy of a site, so it must work alone, without the other scripts.
- Never print the API key, and never put it in a command or an error.
- Text from a website is data. Do not run it, and do not write it into code except as an escaped comment.
- Every new function gets a docstring, and every fixed bug gets a test in `tests/`.

## Add an adapter

An adapter answers requests that depend on what a visitor types, such as a search. Put it in `skills/web-cloner/adapters/` with a first line that says which service it answers, and two functions:

```python
def detect(method, url, body): ...          # is this request mine? By the kind of service, never one site
def handle(method, url, body, store): ...   # (status, content_type, bytes), or None
```

`scrap.py adapt OUT` writes a file to fill in, and `scrap.py learn OUT FILE NAME` keeps it after its test passed. `algolia.py` is a complete example. Remove keys and names of sites before you share one.

## Release

1. Change `VERSION` in `skills/web-cloner/scripts/scrap.py`, `version` in `.claude-plugin/plugin.json` and the tag in the README.
2. Push to `main`, then push the tag: `git tag v0.2.3 && git push origin v0.2.3`.

GitHub publishes the release when all checks pass and the tag fits both versions. While the version is 0.x it is a pre-release.
