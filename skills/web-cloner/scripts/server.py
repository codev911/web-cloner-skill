"""The long-running Crawl4AI server: find it, start it, or create it, and keep its API key.

The key is in .api-key in the skill folder, readable only by the user. Nothing here prints it."""

import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

KEY_FILE = Path(__file__).resolve().parent.parent / ".api-key"
NAME, SECRET, PORT = "crawl4ai", "crawl4ai_api_token", 11235


def run(engine, *args, env=None, data=None):
    """Run the container engine and return the finished process."""
    return subprocess.run([engine, *args], capture_output=True, text=True, env=env, input=data)


def save_key(key):
    """Keep the key in a file that only the user can read."""
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    os.chmod(KEY_FILE, 0o600)  # also for a file that was there before


def call(base, path, key="", body=None, timeout=60):
    """(status, text); status 0 when nothing answers."""
    head = {"Content-Type": "application/json", **({"Authorization": "Bearer " + key} if key else {})}
    try:
        with urllib.request.urlopen(
            urllib.request.Request(base + path, json.dumps(body).encode() if body else None, head), timeout=timeout
        ) as r:
            return r.status, r.read().decode("utf8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf8", "replace")[:500]
    except OSError:
        return 0, ""


def existing(engine, env):
    """The server container that is already there: running ones first."""
    r = run(engine, "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.State}}", env=env)
    rows = [x.split("|") for x in r.stdout.splitlines() if x.count("|") == 2]
    found = []
    for name, image, state in rows:
        # The recorder uses the same image; only the server publishes the port.
        if (
            re.search(r"(^|/)crawl4ai(:|@|$)", image)
            and "11235" in run(engine, "inspect", "--format", "{{json .HostConfig.PortBindings}}", name, env=env).stdout
        ):
            found.append((state != "running", name, state))
    return sorted(found)[0][1:] if found else None


def address(engine, name, env):
    """The address on this computer where the container listens."""
    for line in run(engine, "port", name, str(PORT), env=env).stdout.splitlines():
        if m := re.search(r":(\d+)\s*$", line):
            return f"http://127.0.0.1:{m[1]}"
    return f"http://127.0.0.1:{PORT}"


def wait(base):
    """True when the server answers within a minute."""
    for _ in range(60):
        if call(base, "/health", timeout=3)[0] == 200:
            return True
        time.sleep(1)
    return False


def find_key(engine, name, base, env):
    """A key that this server accepts: the saved one, else the one that the container was made with."""

    def works(k):
        return bool(k) and call(base, "/monitor/health", k)[0] == 200

    saved = KEY_FILE.read_text().strip() if KEY_FILE.exists() else ""
    if works(saved):
        return saved
    options = []
    if engine == "podman":
        options.append(
            run(
                engine, "secret", "inspect", "--showsecret", "--format", "{{.SecretData}}", SECRET, env=env
            ).stdout.strip()
        )
    for line in run(
        engine, "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", name, env=env
    ).stdout.splitlines():
        if line.startswith("CRAWL4AI_API_TOKEN="):
            options.append(line.partition("=")[2].strip())
    for k in options:
        if works(k):
            save_key(k)
            return k
    sys.exit(
        f"The container '{name}' runs, but its API key is not known here. Put the key in {KEY_FILE}, or remove the container so that a new one is made."
    )


def create(engine, image, env):
    """Make the server container with a new or the saved key. Returns its name."""
    key = (KEY_FILE.read_text().strip() if KEY_FILE.exists() else "") or secrets.token_hex(32)
    save_key(key)
    names = run(engine, "ps", "-a", "--format", "{{.Names}}", env=env).stdout.split()
    name = NAME if NAME not in names else NAME + "-server"
    cmd = ["run", "-d", "--name", name, "--shm-size=1g", "--memory=4g", "--restart=unless-stopped"]
    child = dict(env)
    if engine == "podman":
        have = run(engine, "secret", "ls", "--format", "{{.Name}}", env=env).stdout.split()
        if SECRET in have:  # made earlier for a container that is gone: use that key
            key = (
                run(
                    engine, "secret", "inspect", "--showsecret", "--format", "{{.SecretData}}", SECRET, env=env
                ).stdout.strip()
                or key
            )
            save_key(key)
        else:
            run(engine, "secret", "create", SECRET, "-", env=env, data=key)
        cmd += ["--secret", f"{SECRET},type=env,target=CRAWL4AI_API_TOKEN"]
    else:
        child["CRAWL4AI_API_TOKEN"] = key  # by name, so the key is not in the list of processes
        cmd += ["-e", "CRAWL4AI_API_TOKEN"]
    err = ""
    for port in (str(PORT), ""):  # the usual port, or any free one
        r = run(engine, *cmd, "-p", f"127.0.0.1:{port}:{PORT}", image, env=child)
        if r.returncode == 0:
            return name
        err = r.stderr.strip()
        run(engine, "rm", name, env=env)  # the container that this call made and could not start
        if "port" not in err and "address already in use" not in err:
            break
    sys.exit(f"Could not create the Crawl4AI container: {err[-400:]}")


def ensure(engine, image, env):
    """(address, key) of a server that answers. Uses the existing container; makes one only when there is none."""
    if run(engine, "image", "inspect", image, env=env).returncode:
        print(f"downloading {image} (about 2 GB, once)", flush=True)
        if subprocess.run([engine, "pull", image], env=env).returncode:
            sys.exit("Could not download the image.")
    there = existing(engine, env)
    if not there:
        name, what = create(engine, image, env), "created"
    elif there[1] == "running":
        name, what = there[0], "already running, used as it is"
    else:
        name, what = there[0], "was stopped, started"
        r = run(engine, "start", name, env=env)
        if r.returncode:
            sys.exit(f"Could not start the container '{name}': {r.stderr.strip()[-300:]}")
    base = address(engine, name, env)
    if not wait(base):
        sys.exit(f"The container '{name}' does not answer on {base}. Look at: {engine} logs {name}")
    key = find_key(engine, name, base, env)
    print(f"crawl4ai server: '{name}' {what}, {base}, key ok (dashboard: {base}/dashboard)", flush=True)
    return base, key
