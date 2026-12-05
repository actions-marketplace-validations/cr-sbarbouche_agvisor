"""Needs a docker host with real gVisor (the `gvisor` job in ci.yml has it): hardened=True drops every Linux capability and forbids
gaining one, and a sandbox made that way still does its work. Same through `agvisor run --hardened` and AGVISOR_HARDENED.

    AGVISOR_HOST=ssh://user@vm AGVISOR_IMAGE=python:3.12-slim uv run --extra mcp python tests/test_gvisor_hardened.py

AGVISOR_HOST unset -> docker on this machine. AGVISOR_IMAGE: python 3.12+ (the probe is python), already on that host.
"""
import contextlib
import io
import json
import os
import shlex
import tempfile
import uuid
from pathlib import Path

from agvisor import cli, create_sandbox

host, image = os.environ.get("AGVISOR_HOST"), os.environ.get("AGVISOR_IMAGE")
PROBE = r'''
import ctypes, json, os
out = {"no_new_privs": ctypes.CDLL(None).prctl(39, 0, 0, 0, 0)}  # PR_GET_NO_NEW_PRIVS
for name, call in (("chown", lambda: os.chown("/tmp", 1000, 1000)), ("setuid", lambda: os.setuid(1000))):
    try:
        call()
        out[name] = "ok"
    except PermissionError:
        out[name] = "denied"
out["cap"] = {l.split(":")[0]: l.split()[1] for l in open("/proc/self/status") if l.startswith(("CapEff", "CapBnd"))}
print(json.dumps(out))
'''
CMD = f"python3 -c {shlex.quote(PROBE)}"


def probe(sb):
    r = sb.exec(CMD)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return json.loads(r.stdout)


# 1. the difference: a plain sandbox can chown and switch user, a hardened one can do neither
with create_sandbox(image, host=host, network="none") as sb:
    plain = probe(sb)
assert plain["no_new_privs"] == 0 and (plain["chown"], plain["setuid"]) == ("ok", "ok"), plain
assert int(plain["cap"]["CapBnd"], 16) != 0, plain  # docker's default set of capabilities
print("default:  ", plain)

with create_sandbox(image, host=host, network="none", hardened=True) as sb:
    hard = probe(sb)
    assert hard["no_new_privs"] == 1 and (hard["chown"], hard["setuid"]) == ("denied", "denied"), hard
    assert int(hard["cap"]["CapBnd"], 16) == 0 and int(hard["cap"]["CapEff"], 16) == 0, hard  # no capability left
    print("hardened: ", hard)

    # 2. and it still works. Every check runs, so one failure shows all the others too
    def check(label, fn):
        try:
            return None if fn() else f"{label}: wrong result"
        except Exception as e:
            return f"{label}: {type(e).__name__}: {e}"

    def put_get():
        sb.put("/tmp/in.bin", b"\x00\xffdata")
        return sb.get("/tmp/in.bin") == b"\x00\xffdata"

    def dirs():
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.txt").write_text("a")
            sb.put_dir(d, "/tmp/dir")
            sb.exec("mkdir -p /tmp/out && echo b > /tmp/out/b.txt")
            sb.get_dir("/tmp/out", os.path.join(d, "out"))
            return sb.exec("cat /tmp/dir/a.txt").stdout == "a" and Path(d, "out", "b.txt").read_text() == "b\n"

    def job():
        j = sb.spawn("echo from-a-job")
        return j.wait(timeout=30) == 0 and b"from-a-job" in j.read()

    problems = [check("shell", lambda: sb.exec("echo hi").stdout == "hi\n"),
                check("python", lambda: sb.python("print(6 * 7)").stdout.split()[-1] == "42"),  # the first call says "[new python session ...]"
                check("put/get", put_get), check("put_dir/get_dir", dirs), check("spawn", job),
                check("stats", lambda: sb.stats()["pids"] > 0),
                check("pip and venv", lambda: sb.exec("pip --version && python3 -m venv /tmp/v && /tmp/v/bin/pip --version", timeout=120).returncode == 0)]
    problems = [p for p in problems if p]
    assert not problems, problems
    print("hardened sandbox: shell, python, put/get, put_dir/get_dir, jobs, stats, pip and venv all work")

# 3. a named one: its files, snapshots and restore, under the same flags
name = f"hardtest-{uuid.uuid4().hex[:8]}"
sb = create_sandbox(image, name=name, host=host, network="none", hardened=True)
try:
    sb.exec("echo one > f")
    sb.snapshot("s")
    sb.exec("echo two > f")
    sb.restore("s")
    assert sb.exec("cat f").stdout == "one\n" and probe(sb)["chown"] == "denied"  # a restored container is hardened too
finally:
    sb.delete()

# 4. the CLI and the MCP server
extra = ["--host", host] if host else []
out, err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    rc = cli.main(["run", image, "--hardened", *extra, "--", CMD])
assert rc == 0 and json.loads(out.getvalue())["chown"] == "denied", (rc, out.getvalue(), err.getvalue())
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert cli.main(["run", image, *extra, "--", CMD]) == 0
assert json.loads(out.getvalue())["chown"] == "ok"  # off unless asked

os.environ.update(AGVISOR_IDLE_TTL="300", AGVISOR_LIFETIME="900", AGVISOR_HARDENED="1")
from agvisor import mcp_server as m  # noqa: E402

try:
    got = m.run(CMD)
    assert '"chown": "denied"' in got and '"no_new_privs": 1' in got, got
finally:
    m.reset()
print("ok")
