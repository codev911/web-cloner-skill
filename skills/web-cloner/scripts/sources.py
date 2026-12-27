"""Find the public source repositories that a recorded site points to, and clone the chosen ones."""

import json
import os
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit

HOSTS = "github.com gitlab.com bitbucket.org codeberg.org".split()
REPO = re.compile(
    r"(?:https?:)?//(?:www\.)?(raw\.githubusercontent\.com|api\.github\.com/repos|api\.bitbucket\.org/2\.0/repositories|"
    + "|".join(map(re.escape, HOSTS))
    + r")/([A-Za-z0-9][\w.-]*)/([A-Za-z0-9_][\w.-]*)(/(?:-/)?(?:edit|blob|tree|src|raw)/)?",
    re.I,
)
REAL = {
    "raw.githubusercontent.com": "github.com",
    "api.github.com/repos": "github.com",
    "api.bitbucket.org/2.0/repositories": "bitbucket.org",
}
NOT_OWNERS = set(
    "about apps collections contact customer-stories enterprise explore features issues join login marketplace orgs pricing product pulls readme search "
    "security settings signup site sponsors topics trending users account dashboard repo user-attachments".split()
)


def find(out):
    """Every repository that the recording names, the most likely source of the site first."""
    index = json.loads((out / "index.json").read_text("utf8"))
    host = urlsplit(index["origin"]).netloc.split(":")[0]
    brand = re.sub(r"\W", "", max(host.split(".")[:-1] or [host], key=len)).lower()
    files, deep = defaultdict(set), Counter[str]()
    for k, e in index["entries"].items():
        texts = ["//" + k]  # the page may have asked the repository itself for its code
        if e.get("file") and re.search(r"html|javascript|json|text/", e.get("type", "")):
            texts.append((out / "files" / e["file"]).read_text("utf8", "replace").replace("\\/", "/"))
        for text in texts:
            for m in REPO.finditer(unquote(text) if len(text) < 2000 else text):
                service, owner = m[1].lower(), m[2].lower()
                if owner in NOT_OWNERS:
                    continue
                url = f"https://{REAL.get(service, service)}/{owner}/{m[3].lower().removesuffix('.git').rstrip('.')}"
                files[url].add(k)
                deep[url] += bool(m[4]) or service in REAL  # a link to one file, such as "edit this page"
    score = lambda u: (
        (brand in re.sub(r"\W", "", urlsplit(u).path).lower()) * 1000 + min(deep[u], 300) + min(len(files[u]), 100),
        u,
    )
    return [
        {"url": u, "files": len(files[u]), "links_to_code": deep[u], "name_fits": score(u)[0] >= 1000}
        for u in sorted(files, key=score, reverse=True)
    ]


def git(*args, timeout=60):
    """Run git without ever asking for a password."""
    # No question for a password: a repository that asks for one is not public.
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
        "GCM_INTERACTIVE": "never",
        "GIT_LFS_SKIP_SMUDGE": "1",
    }
    try:
        return subprocess.run(
            ["git", "-c", "credential.helper=", *args], capture_output=True, text=True, env=env, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "", "no answer in time")


def show(out):
    """Print and store the public repositories that the site names."""
    found = find(out)
    if not shutil.which("git"):
        print("sources: git is not installed, so nothing was checked")
        return
    with ThreadPoolExecutor(5) as ex:
        for r, ok in zip(
            found[:15],
            ex.map(lambda r: git("ls-remote", r["url"], "HEAD", timeout=25).returncode == 0, found[:15]),
            strict=True,
        ):
            r["public"] = ok
    open_ones = [r for r in found[:15] if r["public"]]
    (out / "sources.json").write_text(json.dumps(open_ones, indent=1))
    print(f"sources: {len(found)} repositories named, the most likely {len(open_ones)} that can be cloned:")
    for r in open_ones:
        print(
            f"  {r['url']}  ({r['links_to_code']} links to code, in {r['files']} files{', name fits the site' if r['name_fits'] else ''})"
        )


def clone(out, urls):
    """Clone the chosen repositories into OUT/source. Returns the exit code."""
    bad = 0
    for url in urls:
        p = urlsplit(url)
        parts = [x for x in p.path.removesuffix(".git").split("/") if x]
        if (
            p.scheme != "https"
            or p.netloc not in HOSTS
            or len(parts) < 2
            or any(not re.fullmatch(r"[A-Za-z0-9_][\w.-]*", x) for x in parts)
        ):
            print(f"clone: not the address of a public repository: {url}")
            bad += 1
            continue
        to = out / "source" / p.netloc / "/".join(parts)
        if to.exists():
            print(f"clone: already there: {to}")
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        r = git("clone", "--depth", "1", "--single-branch", "--no-tags", "--", url, str(to), timeout=1800)
        if r.returncode:
            print(f"clone: {url} failed: {r.stderr.strip()[-300:]}")
            bad += 1
            continue
        terms = sorted(f.name for f in to.iterdir() if re.match(r"(?i)(licen[cs]e|copying)", f.name))
        print(f"clone: {to}  (license: {', '.join(terms) or 'no license file, so the owner keeps all rights'})")
    return 1 if bad else 0
