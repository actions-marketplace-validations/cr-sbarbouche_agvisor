"""Needs a docker host with real gVisor (the `gvisor` job in ci.yml has it): fork() starts new sandboxes from one snapshot, each its own
named sandbox with the parent's settings; the parent and the snapshot are not touched.

    AGVISOR_HOST=ssh://user@vm AGVISOR_IMAGE=python:3.12-slim uv run python tests/test_gvisor_fork.py

AGVISOR_HOST unset -> docker on this machine. AGVISOR_IMAGE: any image already on that host (needs sh, rm, cp, ls).
"""
import os
import shlex
import uuid

from agvisor import Limits, create_sandbox, list_sandboxes

host, image = os.environ.get("AGVISOR_HOST"), os.environ.get("AGVISOR_IMAGE")
name = f"forktest-{uuid.uuid4().hex[:8]}"
CHOWN = "python3 -c " + shlex.quote("import os\ntry:\n    os.chown('/tmp', 1000, 1000)\n    print('ok')\nexcept PermissionError:\n    print('denied')")
sb = create_sandbox(image, name=name, host=host, network="none", env={"MODE": "ci"}, hardened=True, limits=Limits(memory="512m"))
kids = []
try:
    sb.exec("mkdir -p repo/sub && echo base > repo/f && echo deep > repo/sub/x && ln -s f repo/link && echo cfg > .hidden")
    sb.snapshot("base")
    sb.exec("echo late > repo/late")  # after the snapshot: no fork may see it
    kids = [sb.fork("base") for _ in range(3)]
    assert len({k.name for k in kids}) == 3 and all(k.name.startswith(f"agvisor-{name}-f") for k in kids), [k.name for k in kids]

    # 1. every fork starts from the snapshot, exactly (files, nested, links, hidden), and not from what the parent did later
    for k in kids:
        out = k.exec("cat repo/f repo/sub/x .hidden; readlink repo/link; ls repo").stdout
        assert out.split() == ["base", "deep", "cfg", "f", "f", "link", "sub"], out

    # 2. then they go their own ways: each sees its own attempt, the parent none of them
    for i, k in enumerate(kids):
        k.exec(f"echo attempt-{i} > repo/attempt")
    for i, k in enumerate(kids):
        assert k.exec("cat repo/attempt; ls repo").stdout.split() == [f"attempt-{i}", "attempt", "f", "link", "sub"]
    assert sb.exec("ls repo").stdout.split() == ["f", "late", "link", "sub"]  # the parent kept its own state and was never frozen

    # 3. the parent's settings came along: environment, hardening, memory cap
    k = kids[0]
    assert k.exec("echo $MODE").stdout.strip() == "ci"
    assert k.exec(CHOWN).stdout.strip() == "denied", "a fork of a hardened sandbox is hardened"
    assert k.stats()["memory_limit"] == 512 * 2**20, k.stats()

    # 4. they are named sandboxes: listed, stop() keeps their files, and they outlive the parent's container
    assert {k.name for k in kids} <= {s.name for s in list_sandboxes(host)}
    k.stop()
    k.start()
    assert k.exec("cat repo/attempt").stdout.strip() == "attempt-0"
    sb.stop()
    assert k.exec("cat repo/f").stdout.strip() == "base"
    again = sb.fork("base")  # the parent need not be running
    kids.append(again)
    assert again.exec("cat repo/f").stdout.strip() == "base"

    # 5. refused, and nothing of anyone's is wiped
    for args, kw in ((("nope",), {}), (("base",), {"name": name}), (("base",), {"name": kids[1].name.removeprefix("agvisor-")}),
                     (("base",), {"name": "bad name"})):
        try:
            sb.fork(*args, **kw)
        except ValueError:
            continue
        raise AssertionError(f"fork{args}{kw} was accepted")
    assert kids[1].exec("cat repo/attempt").stdout.strip() == "attempt-1"  # a name clash did not overwrite it
    assert sb.start().exec("cat repo/late").stdout.strip() == "late"  # the parent's data dir is as it was
    assert sb.list_snapshots() == ["base"]

    # 6. a fork's snapshots and delete() are its own; the parent's snapshot survives them
    kids[2].snapshot("mine")
    assert kids[2].list_snapshots() == ["mine"] and sb.list_snapshots() == ["base"]
    kids.pop().delete()  # `again`
    assert sb.list_snapshots() == ["base"]
    explicit = sb.fork("base", name=f"{name}-explicit")
    kids.append(explicit)
    assert explicit.name == f"agvisor-{name}-explicit" and explicit.exec("cat repo/f").stdout.strip() == "base"
finally:
    for s in kids:
        s.delete()
    sb.delete()
print("ok")
