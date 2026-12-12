"""Needs a docker host with real gVisor (the `gvisor` job in ci.yml has it): metadata and list filters, auto_resume
(unpausing, restarting a gone container on its volume, never re-running a command lost midway) and wait_for.

    AGVISOR_HOST=ssh://user@vm AGVISOR_IMAGE=python:3.12-slim uv run python tests/test_gvisor_lifecycle.py

AGVISOR_HOST unset -> docker on this machine. AGVISOR_IMAGE: Debian/Ubuntu-based with python3, already on that host.
"""
import os
import threading
import time
import uuid

from agvisor import SandboxGone, create_sandbox, list_sandboxes

host, image = os.environ.get("AGVISOR_HOST"), os.environ.get("AGVISOR_IMAGE")
tag = uuid.uuid4().hex[:8]
kw = dict(image=image, host=host, network="none")
made = []


def make(**more):
    sb = create_sandbox(**kw, **more)
    made.append(sb)
    return sb


try:
    # 1. metadata: stored with the container, read back by list_sandboxes(), filterable, kept by a fork
    a = make(name=f"lc-a-{tag}", metadata={"suite": tag, "role": "a"})
    b = make(name=f"lc-b-{tag}", metadata={"suite": tag, "role": "b"})
    c = make(name=f"lc-c-{tag}")
    mine = {s.name: s for s in list_sandboxes(host, metadata={"suite": tag})}
    assert set(mine) == {a.name, b.name} and mine[a.name].metadata == {"suite": tag, "role": "a"}, mine
    assert [s.name for s in list_sandboxes(host, metadata={"suite": tag, "role": "b"})] == [b.name]
    assert c.name in {s.name for s in list_sandboxes(host)} and next(s for s in list_sandboxes(host) if s.name == c.name).metadata == {}
    b.pause()
    assert {s.name for s in list_sandboxes(host, metadata={"suite": tag}, state="paused")} == {b.name}
    assert {s.name for s in list_sandboxes(host, metadata={"suite": tag}, state="running")} == {a.name}
    b.resume()
    kid = a.fork()  # as it is now
    made.append(kid)
    assert kid.metadata == {"suite": tag, "role": "a"} and {s.name for s in list_sandboxes(host, metadata={"suite": tag})} == {a.name, b.name, kid.name}
    a.stop()
    assert {s.name for s in list_sandboxes(host, metadata={"suite": tag}, state="stopped")} == set()  # a named container is removed: only its volume stays

    # 2. auto_resume: a freeze is undone, a gone container is replaced on the same volume
    r = make(name=f"lc-r-{tag}", auto_resume=True)
    r.exec("echo kept > kept; echo lost > /var/tmp/outside")
    r.pause()
    assert r.exec("cat kept").stdout.strip() == "kept"
    r._docker("rm", "-f", r.name)  # gone, as if it had expired
    assert r.exec("cat kept").stdout.strip() == "kept"  # a new container on the same volume...
    assert r.exec("test -e /var/tmp/outside").returncode != 0  # ...and a new one: what lived outside /workspace is gone
    assert r.exec("echo $PWD").stdout.strip() == "/workspace"

    # a command the container lost midway is not run a second time
    got = []

    def long_command():
        try:
            got.append(r.exec("echo run >> runs; sleep 60", timeout=90))
        except SandboxGone as e:
            got.append(e)

    t = threading.Thread(target=long_command)
    t.start()
    time.sleep(3)
    r._docker("rm", "-f", r.name)
    t.join(120)
    assert not t.is_alive() and len(got) == 1, got
    print("a container removed under a running exec():", repr(got[0]) if isinstance(got[0], Exception) else (got[0].returncode, got[0].stderr[-150:]))
    # docker reports it as SandboxGone (lost_command) or as a plain non-zero exit: either way the command ran once and failed
    assert (got[0].lost_command if isinstance(got[0], SandboxGone) else got[0].returncode != 0), got
    assert r.exec("cat runs").stdout.split() == ["run"]  # once: the next call restarted the sandbox, and only looked
    r.stop()  # stop() is final
    try:
        r.exec("echo hi")
    except SandboxGone:
        pass
    else:
        raise AssertionError("a stopped sandbox came back")
    r.start()
    assert r.exec("cat kept").stdout.strip() == "kept"

    plain = make(name=f"lc-p-{tag}")  # off by default
    plain._docker("rm", "-f", plain.name)
    try:
        plain.exec("echo hi")
    except SandboxGone as e:
        assert not e.lost_command
    else:
        raise AssertionError("auto_resume is opt-in")

    # 3. wait_for: files, ports, timeouts
    w = make(lifetime=300)
    w.spawn("sleep 3; touch /tmp/ready")
    t0 = time.monotonic()
    w.wait_for("[ -e /tmp/ready ]", timeout=60)
    assert 2 < time.monotonic() - t0 < 30
    t0 = time.monotonic()
    try:
        w.wait_for("false", timeout=3)
    except TimeoutError:
        assert 3 <= time.monotonic() - t0 < 20
    else:
        raise AssertionError("a command that never succeeds timed out as TimeoutError")
    w.spawn("sleep 3; exec python3 -m http.server 8000 --bind 127.0.0.1")  # loopback only: still a listener
    w.wait_for_port(8000, timeout=60)
    assert "Directory listing" in w.exec("python3 -c \"import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000').read().decode())\"").stdout
    try:
        w.wait_for_port(9999, timeout=2)
    except TimeoutError:
        pass
    else:
        raise AssertionError("nothing listens on 9999")
finally:
    for sb in made:
        try:
            sb.delete()
        except Exception as e:  # keep cleaning up
            print("cleanup:", e)
print("ok")
