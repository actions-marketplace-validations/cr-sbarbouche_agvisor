"""Needs a docker host with real gVisor and internet (the `gvisor` job in ci.yml has both): egress=["*"] is an open network that is logged and
shut to private addresses; egress_seen() is then the allowlist the code needs, and egress=sb.egress_seen() runs it under that list.

    AGVISOR_HOST=ssh://user@vm AGVISOR_IMAGE=python:3.12-slim uv run --extra mcp python tests/test_gvisor_egress_learn.py

AGVISOR_HOST unset -> docker on this machine. AGVISOR_IMAGE: python 3.12+, with pip, already on that host: it is the sandbox image here and
the proxy image (python:3.12-slim) must be on the host too.
"""
import contextlib
import io
import os
import shlex

from agvisor import cli, create_sandbox

host, image = os.environ.get("AGVISOR_HOST"), os.environ.get("AGVISOR_IMAGE")
extra = ["--host", host] if host else []
FETCH = ("import urllib.request as u, urllib.error as e\n"
         "try: print(u.urlopen({!r}, timeout=20).status)\n"
         "except e.HTTPError as x: print(x.code, x.read().decode()[:120])\n"  # plain http: the proxy's own 403 says "agvisor egress: ..."
         "except Exception as x: print('error', x)")  # https: "Tunnel connection failed: 403 Forbidden"
PIP = "pip install --quiet --no-cache-dir --retries 0 --timeout 15 --target /tmp/t six"


def status(sb, url):
    return sb.exec(f"python3 -c {shlex.quote(FETCH.format(url))}", timeout=60).stdout.strip()


def refused(sb, url):  # the proxy said no (not the site)
    out = status(sb, url)
    return "agvisor egress" in out or "Tunnel connection failed: 403" in out


def reached(sb, url):  # the request went through to the site, whatever the site then said
    out = status(sb, url)
    assert "agvisor egress" not in out and not out.startswith("error"), f"{url}: {out}"
    return True


# 1. run the code open: pip, https and plain http all work, and what they reached is written down
with create_sandbox(image, host=host, egress=["*"], lifetime=900) as sb:
    assert sb.egress_rules() == ["*"] and sb.egress_seen() == [] and sb.egress_denied() == []
    r = sb.exec(f"{PIP} && ls /tmp/t | head -3", timeout=120)
    assert r.returncode == 0 and "six" in r.stdout, (r.stdout, r.stderr)
    assert reached(sb, "https://example.com/") and reached(sb, "http://example.net/")

    # open to the internet, not to what is behind the docker host: metadata, private ranges
    for url in ("http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/", "http://192.168.1.1/", "http://172.16.0.1/"):
        assert refused(sb, url), (url, status(sb, url))
    assert "169.254.169.254:80" in sb.egress_denied(), sb.egress_denied()

    seen = sb.egress_seen()
    assert {"pypi.org:443", "files.pythonhosted.org:443", "example.com:443", "example.net:80"} <= set(seen), seen
    assert not any(h.startswith(("169.254.", "10.0.0.1:", "192.168.", "172.16.")) for h in seen), seen  # a refusal is not "seen"
    assert len(seen) == len(set(seen))
    print("seen:", seen)

    # a carve-out works on `*`; the CLI reads the same list
    sb.deny("example.com")
    assert refused(sb, "https://example.com/") and "example.com:443" in sb.egress_seen()  # it was reached before the deny
    sb.allow("example.com")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["egress", sb.name, "--seen", *extra]) == 0
    assert out.getvalue().split() == seen, out.getvalue()
    try:
        cli.main(["egress", sb.name, "--seen", "--denied", *extra])  # one question at a time
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("--seen and --denied together were accepted")
try:
    sb.egress_seen()
except Exception as e:
    assert type(e).__name__ == "SandboxGone", e
else:
    raise AssertionError("a stopped sandbox answered")

# 2. the payoff: the same code, under exactly that list. It still works; what it never used is refused
with create_sandbox(image, host=host, egress=seen, lifetime=900) as sb2:
    r = sb2.exec(f"{PIP} && ls /tmp/t | head -3", timeout=120)
    assert r.returncode == 0 and "six" in r.stdout, (r.stdout, r.stderr)
    assert reached(sb2, "https://example.com/")
    assert refused(sb2, "https://example.org/") and refused(sb2, "https://www.python.org/")
    assert sb2.egress_denied() == ["example.org:443", "www.python.org:443"], sb2.egress_denied()

# 3. `agvisor run --learn`: the command's own exit code, and the list on stderr
out, err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    rc = cli.main(["run", image, "--learn", *extra, "--", PIP])
lines = err.getvalue().splitlines()
assert rc == 0 and lines[0].startswith("agvisor: the command reached") and {"pypi.org:443", "files.pythonhosted.org:443"} <= set(lines[1:]), (rc, err.getvalue())
try:
    with contextlib.redirect_stderr(io.StringIO()):
        cli.main(["run", image, "--learn", "--egress", "pypi.org", *extra, "--", "true"])  # two answers to one question
except SystemExit as e:
    assert e.code == 2
else:
    raise AssertionError("--learn with --egress was accepted")
print(err.getvalue().strip())

# 4. the MCP server: AGVISOR_EGRESS="*", the agent can read what was refused, you read what it reached
os.environ.update(AGVISOR_EGRESS="*", AGVISOR_IDLE_TTL="300", AGVISOR_LIFETIME="900")
from agvisor import mcp_server as m  # noqa: E402

try:
    got = m.run(PIP)
    assert got.rstrip().endswith("[exit 0]"), got
    assert "403" in m.run(f"python3 -c {shlex.quote(FETCH.format('http://169.254.169.254/'))}")
    assert m.egress_blocked() == "169.254.169.254:80"
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["egress", m._sb.name, "--seen", *extra]) == 0
    assert "pypi.org:443" in out.getvalue().split(), out.getvalue()
finally:
    m.reset()
print("ok")
