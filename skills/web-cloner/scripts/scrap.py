#!/usr/bin/env python3
"""Make a working offline copy of a website. Runs a browser in the Crawl4AI container image.

  python3 scrap.py all    URL OUT [options]   record, verify offline, repair, repeat
  python3 scrap.py record URL OUT [options]   record only (continues an unfinished run)
  python3 scrap.py verify OUT [--sample N]    open every page without a network and compare with the live site
  python3 scrap.py repair OUT                 fetch what the last verify missed
  python3 scrap.py test   OUT FILE.py         run your own checks: async def run(page, check)
  python3 scrap.py monitor OUT [LOG] [PORT]   watch a run in the browser, on http://localhost:8098
  python3 scrap.py serve  OUT [PORT]          open the copy on http://localhost:PORT (default 8099)
  python3 scrap.py adapt  OUT                 answer requests that have no recording: library adapter, or a file to fill in
  python3 scrap.py learn  OUT FILE NAME       keep an adapter that passed the test in the skill, for the next site
  python3 scrap.py adapters                   list the adapters that the skill knows
  python3 scrap.py sources OUT                find public Git repositories that the site points to
  python3 scrap.py clone  OUT URL...          clone the chosen ones to OUT/source
  python3 scrap.py text   OUT                 write every page as Markdown to OUT/text
  python3 scrap.py init                       find, start or create the Crawl4AI server container
  python3 scrap.py selftest DIR               test the recorder on a small built-in site
  python3 scrap.py engine                     show which container engine is used

Options:
  --only            this page alone
  --depth N         pages up to N clicks from the start; 0 = no limit (default)
  --max-pages N     stop after N pages; 0 = no limit (default)
  --prefix /docs    only addresses that start with this
  --exclude '/x/*'  leave these out; can be given more than once
  --workers N       pages at the same time (default 4); 1 is gentle for a small site
  --seeds FILE      extra addresses, one a line
Environment: SCRAP_CONTAINER_ENGINE=podman|docker  SCRAP_IMAGE=...

This product includes software developed by UncleCode (https://x.com/unclecode) as part of the Crawl4AI project (https://github.com/unclecode/crawl4ai).
"""

import html
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import adapters
import server
import sources

VERSION = "0.2.2"  # the release workflow compares it with the tag
KIT = Path(__file__).resolve().parent
PYTHON = "python" if os.name == "nt" else "python3"
IMAGE = os.environ.get("SCRAP_IMAGE", "docker.io/unclecode/crawl4ai:0.9.7")
START = {
    "podman": "Linux: systemctl --user restart podman.socket. Mac, Windows: podman machine start",
    "docker": "Linux: sudo systemctl start docker. Mac, Windows, WSL: start Docker Desktop",
}


def engine_env():
    """The environment for the container engine."""
    env = dict(os.environ)
    # A snap editor points this at a folder that changes with every update; rootless Podman then refuses to start.
    if "/snap/" in env.get("XDG_DATA_HOME", ""):
        del env["XDG_DATA_HOME"]
    return env


def probe(name):
    """None when the engine answers `info`, else the reason. A program on PATH is not yet a running engine."""
    if not shutil.which(name):
        return "not on PATH"
    for wait in (0.75, 0):  # an engine that is starting or locked fails once and then answers
        try:
            r = subprocess.run([name, "info"], capture_output=True, text=True, env=engine_env(), timeout=30)
            if r.returncode == 0:
                return None
            why = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0]
        except (OSError, subprocess.TimeoutExpired) as e:
            why = str(e)
        time.sleep(wait)
    return why


def find_engine():
    """Podman first, because it needs no root daemon, then Docker. A forced engine never falls back to the other."""
    forced = os.environ.get("SCRAP_CONTAINER_ENGINE", "").strip().lower()
    if forced not in ("", "podman", "docker"):
        sys.exit(f"SCRAP_CONTAINER_ENGINE is '{forced}'. It takes podman or docker.")
    failed = {}
    for name in [forced] if forced else ["podman", "docker"]:
        failed[name] = probe(name)
        if failed[name] is None:
            return name
    print("No container engine answered `info`:", file=sys.stderr)
    for name, why in failed.items():
        print(
            f"  {name:7} {why}" + ("" if why == "not on PATH" else f"\n          start it. {START[name]}"),
            file=sys.stderr,
        )
    if all(w == "not on PATH" for w in failed.values()):
        print("Install one: podman (no root daemon) or docker, from the system's package manager.", file=sys.stderr)
    sys.exit(2)


def container(engine, out, script, args, online):
    """Run one script of the kit in a container that is removed afterwards. Returns its exit code."""
    name = f"web-cloner-{os.getpid()}-{int(time.time())}"
    cmd = [
        engine,
        "run",
        "--rm",
        "--name",
        name,
        "--init",
        "--shm-size=1g",
        "--memory=5g",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--security-opt=label=disable",
        "-v",
        f"{KIT}:/kit:ro",
        "-v",
        f"{out}:/out",
        "-w",
        "/out",
        "-e",
        "PYTHONUNBUFFERED=1",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
    ]
    # Files in OUT must belong to the user: root is the user in rootless Podman, but the real root in Docker.
    if engine == "podman":
        cmd += ["--user", "0:0"]
    elif hasattr(os, "getuid"):
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    if not online:
        cmd += ["--network=none"]
    cmd += ["--entrypoint", "python3", IMAGE, f"/kit/{script}", *args]
    try:
        return subprocess.run(cmd, env=engine_env()).returncode
    except BaseException:  # stopped by the user: the container must not go on alone
        subprocess.run([engine, "kill", name], capture_output=True, env=engine_env())
        raise


def write_text(out, base, key):
    """Stored pages to Markdown. The server gets the stored HTML, so the live site is not asked again."""
    pages = {u: m for u, m in json.loads((out / "pages.json").read_text()).items() if m.get("rendered")}

    def one(item):
        u, m = item
        page = (out / m["rendered"]).read_text("utf8")
        page = re.sub(
            r"<(script|style|svg|noscript)\b.*?</\1\s*>|<link\b[^>]*>|<base\b[^>]*>", "", page, flags=re.S | re.I
        )
        page = re.sub(
            r'(\s(?:href|src)=")([^"]*)"',
            lambda x: x[1] + ("" if x[2].startswith("data:") else html.escape(urljoin(u, html.unescape(x[2])))) + '"',
            page,
        )
        for _ in range(2):
            status, answer = server.call(base, "/md", key, {"url": "raw:" + page, "f": "raw"}, 120)
            if status == 200:
                f = out / "text" / Path(m["rendered"]).relative_to("rendered").with_suffix(".md")
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(f"<!-- {u} -->\n\n{json.loads(answer)['markdown']}", "utf8")
                return None
            time.sleep(2)
        return f"{u}: {status} {answer[:150]}"

    with ThreadPoolExecutor(4) as ex:
        bad = [x for x in ex.map(one, pages.items()) if x]
    print(f"text: {len(pages) - len(bad)} of {len(pages)} pages in {out / 'text'}", *bad[:5], sep="\n  ", flush=True)


def quote(x):
    """Quote for the shell of this system."""
    return f'"{x}"' if os.name == "nt" else shlex.quote(str(x))


def write_readme(out):
    """How to open the copy, what is in it and what was proven. Written again after every run, from the reports."""
    read = lambda n: json.loads((out / n).read_text("utf8")) if (out / n).exists() else {}
    index, pages, report, test = read("index.json"), read("pages.json"), read("report.json"), read("test-report.json")
    good = [u for u, m in pages.items() if 0 < m.get("status", 0) < 400]
    dead = [u for u, m in pages.items() if m.get("status", 0) >= 400 and u not in read("failed.json").get("pages", {})]
    lines = [
        f"# Salinan offline {urlsplit(index['origin']).netloc}",
        "",
        f"Sumber: {index['origin']}  ",
        f"Diperbarui: {time.strftime('%Y-%m-%d %H:%M')}  ",
        f"Dibuat dengan: web-cloner {VERSION}",
        "",
        "## Cara menjalankan",
        "",
        "Butuh Python 3.10 atau lebih baru. Tidak perlu internet, Podman, atau Docker.",
        "",
        "```bash",
        "cd " + quote(out),
        f"{PYTHON} serve.py",
        "```",
        "",
        "Buka <http://localhost:8099>. Hentikan dengan `Ctrl+C`. Kalau port 8099 terpakai: `"
        + PYTHON
        + " serve.py 8100`.",
        "",
        "Jangan buka file HTML langsung (`file://`): browser memblokir JavaScript dan datanya. Jendela private/incognito juga bisa gagal.",
        "",
        "## Hasil pengecekan",
        "",
        f"- {len(good)} halaman dan {len(index['entries'])} respons terekam.",
    ]
    if report:
        same, clicks = report["pages"] - len(report["different"]), report["navigation"].values()
        lines += [
            f"- {same} dari {report['pages']} halaman yang dicek cocok dengan situs asli, tanpa jaringan.",
            f"- {sum(v == 'ok' for v in clicks)} dari {len(clicks)} klik link berhasil.",
            f"- {len(report['missing'])} permintaan tidak punya rekaman.",
        ]
        lines += [f"  - Beda: {u}: {'; '.join(d)[:200]}" for u, d in list(report["different"].items())[:20]]
        if report["needs_internet"]:
            lines.append("- Tetap butuh internet: " + ", ".join(report["needs_internet"]) + ".")
    else:
        lines.append("- Belum dicek. Jalankan `verify`.")
    if test:
        lines.append(
            "- Tes fitur: "
            + (
                "lolos semua."
                if not test["failed"] and not test["missing"]
                else "gagal: " + (", ".join(test["failed"]) or "ada permintaan tanpa rekaman") + "."
            )
        )
    else:
        lines.append("- Tes fitur (tema, pencarian, dan lainnya) belum dijalankan.")
    lost = read("failed.json")
    for what, name in (("pages", "halaman"), ("files", "file")):
        if lost.get(what):
            lines.append(
                f'- {len(lost[what])} {name} gagal diambil setelah dicoba berulang (lihat `failed.json`). Jalankan perintah di "Memperbarui" untuk mencobanya lagi.'
            )
    if dead:
        lines.append(f"- {len(dead)} link memang mati di situs asli.")
    state = read("state.json")
    chosen = state.get("options", {})
    limits = "".join(
        f" --{n.replace('_', '-')} {quote(chosen[n])}"
        for n in ("depth", "max_pages", "prefix")
        if chosen.get(n) not in (None, 0, "/")
    )
    limits += "".join(" --exclude " + quote(x) for x in chosen.get("exclude", []))
    if state.get("waiting"):
        lines.append(
            f"- {len(state['waiting'])} halaman lain diketahui tapi di luar batas yang dipilih ({limits.strip() or 'tanpa batas'}), jadi tidak ikut disalin."
        )
    names = {
        "serve.py": "server lokal",
        "files/": "semua file asli, per host",
        "index.json": "daftar alamat ke file",
        "pages.json": "daftar halaman dan ukurannya",
        "source/": "kode sumber dari repo publik",
        "sources.json": "repo publik yang disebut situs ini",
        "adapters/": "jawaban untuk pencarian dan sejenisnya",
        "text/": "isi tiap halaman dalam Markdown",
        "rendered/": "HTML setelah JavaScript jalan",
        "screenshots/": "tangkapan layar versi offline",
        "report.json": "hasil pengecekan lengkap",
    }
    lines += [
        "",
        "## Isi folder",
        "",
        "| Nama | Isi |",
        "| --- | --- |",
        *(f"| `{n}` | {d} |" for n, d in names.items() if (out / n).exists()),
        "",
        "Untuk dipindah ke komputer lain, yang wajib dibawa: `serve.py`, `index.json`, `pages.json`, `files/`, `text/`, dan `adapters/` kalau ada.",
        "",
        "## Memperbarui",
        "",
        "```bash",
        f"{PYTHON} {quote(KIT / 'scrap.py')} all {quote(index['origin'])} {quote(out)}{limits}",
        "```",
        "",
        "Perintah ini melanjutkan rekaman yang ada. Untuk rekaman yang benar-benar baru, pakai folder kosong.",
        "",
        "## Batasan",
        "",
        "- Login, pembayaran, koneksi langsung (WebSocket), dan menyimpan data tidak berfungsi.",
        "- Desain dan isinya milik pemilik situs. Pakai secara lokal, jangan dipublikasikan.",
        "",
    ]
    (out / "README.md").write_text("\n".join(lines), "utf8")
    print(f"readme: {out / 'README.md'}", flush=True)


def main():
    """Read the command line and run one command. Returns the exit code."""
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if a[0] == "--version":
        print(VERSION)
        return 0
    cmd, rest = a[0], a[1:]
    if cmd == "engine":
        print(find_engine())
        return 0
    if cmd == "adapters":
        adapters.show()
        return 0
    if cmd == "monitor":
        return subprocess.run([sys.executable, str(KIT / "monitor.py"), *rest]).returncode
    if cmd == "selftest":
        out = Path(rest[0]).resolve() if rest else sys.exit("selftest needs an empty folder")
        out.mkdir(parents=True)
        return container(find_engine(), out, "selftest.py", [], False)
    if cmd == "init":
        server.ensure(find_engine(), IMAGE, engine_env())
        return 0
    url = rest.pop(0) if cmd in ("all", "record") and rest else None
    if not rest or cmd not in (
        "all",
        "record",
        "verify",
        "repair",
        "test",
        "serve",
        "text",
        "adapt",
        "learn",
        "sources",
        "clone",
    ):
        sys.exit(__doc__)
    if url and urlsplit(url).scheme not in ("http", "https"):
        sys.exit(f"Not a web address: {url}")
    out, opts = Path(rest[0]).expanduser().resolve(), rest[1:]
    if cmd in ("all", "record"):
        if out.exists() and any(out.iterdir()) and not (out / "index.json").exists():
            sys.exit(f"{out} has files that are not from this tool. Choose an empty folder.")
        out.mkdir(parents=True, exist_ok=True)
        if "--seeds" in opts:
            i = opts.index("--seeds") + 1
            shutil.copyfile(opts[i], out / "seeds.txt")
            del opts[i - 1 : i + 1]
    elif not (out / "index.json").exists():
        sys.exit(f"{out} is not a copy made by this tool.")
    if (out / "index.json").exists() or url:
        shutil.copyfile(KIT / "serve.py", out / "serve.py")
    if cmd == "serve":
        return subprocess.run([sys.executable, str(out / "serve.py"), *opts]).returncode
    if cmd == "sources":
        sources.show(out)
        write_readme(out)
        return 0
    if cmd == "clone":
        code = sources.clone(out, opts)
        write_readme(out)
        return code
    if cmd == "adapt":
        return 1 if adapters.adapt(out) else 0
    if cmd == "learn":
        if len(opts) != 2:
            sys.exit("learn needs: OUT FILE NAME")
        return adapters.learn(out, *opts)
    engine = find_engine()
    print(f"engine: {engine}", flush=True)
    if cmd in ("all", "record", "text"):
        base, key = server.ensure(engine, IMAGE, engine_env())
    if cmd == "text":
        write_text(out, base, key)
        return 0
    if cmd == "test":
        shutil.copyfile(opts[0], out / "checks.py")
        code = container(engine, out, "verify.py", ["--checks"], False)
        for _ in range(3):  # an answered search shows links, and these ask for more files
            missing = json.loads((out / "test-report.json").read_text())["missing"] if code == 1 else []
            asked = [m for m in missing if m["method"] != "GET" or "?" in m["url"]]
            if not missing or asked and adapters.adapt(out):
                break
            if len(asked) < len(missing):
                print("\n== repair", flush=True)
                if container(engine, out, "record.py", ["--repair"], True):
                    break
            print("\n== test again", flush=True)
            code = container(engine, out, "verify.py", ["--checks"], False)
        write_readme(out)
        return code
    if cmd == "verify":
        code = container(engine, out, "verify.py", opts, False)
        write_readme(out)
        return code
    if cmd == "repair":
        return container(engine, out, "record.py", ["--repair"], True)
    code = container(engine, out, "record.py", [url, *opts], True)
    if code or cmd == "record":
        if not code:
            write_readme(out)
        return code
    before = None
    for n in range(1, 5):
        print(f"\n== verify {n}: every page, no network", flush=True)
        code = container(engine, out, "verify.py", [], False)
        if code not in (0, 1):
            return code
        if not (out / "report.json").exists():
            sys.exit("verify stopped before it could compare: read the error above")
        missing = json.loads((out / "report.json").read_text())["missing"]
        if any(m["method"] != "GET" for m in missing):
            adapters.adapt(out)
        lost = json.loads((out / "failed.json").read_text())["pages"]
        if not missing and not lost or (missing, lost) == before:
            break
        before = missing, lost
        print("\n== repair", flush=True)
        if container(engine, out, "record.py", ["--repair"], True):
            return 1
    if json.loads((out / "failed.json").read_text())["pages"]:
        code = 1  # verify cannot compare a page that was never recorded
        print(f"\nPages still failed: {out / 'failed.json'}. Run the same command later: it starts with these.")
    write_text(out, base, key)  # after the repairs: they can add pages
    sources.show(out)
    write_readme(out)
    print(
        f"\n{'PASS' if code == 0 else 'NOT DONE: read ' + str(out / 'report.json')}\nOpen it: {PYTHON} {quote(out / 'serve.py')}"
    )
    return code


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # a Windows console cannot show every letter
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main())
