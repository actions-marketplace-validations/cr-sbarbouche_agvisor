"""Needs a docker host with real gVisor and internet (the `gvisor` job in ci.yml has both): `agvisor doctor` passes there, and
fails the gVisor check where the containers are plain runc.

    AGVISOR_HOST=ssh://user@vm AGVISOR_IMAGE=python:3.12-slim uv run python tests/test_gvisor_doctor.py

AGVISOR_HOST unset -> docker on this machine. AGVISOR_IMAGE: python 3.12+ on a Debian base (the egress= check needs python3).
"""
import io
import os

from agvisor import doctor

host, image = os.environ.get("AGVISOR_HOST"), os.environ.get("AGVISOR_IMAGE")

out = io.StringIO()
ok = doctor.run(host, image, out=out)
print(out.getvalue(), end="")
assert ok and [l.split()[0] for l in out.getvalue().splitlines()] == ["ok"] * 7, out.getvalue()

out = io.StringIO()  # the control: runc is registered in every docker, and it is not a sandbox
ok = doctor.run(host, image, runtime="runc", out=out)
print(out.getvalue(), end="")
assert not ok and "FAIL  gVisor, not plain runc" in out.getvalue(), out.getvalue()
print("ok")
