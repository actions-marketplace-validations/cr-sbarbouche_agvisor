"""agvisor doctor: start throwaway sandboxes on a docker host and check, from inside them, that what agvisor promises holds."""
import contextlib
import json
import sys

from .limits import Limits
from .sandbox import Sandbox, SandboxGone, create_sandbox


class _Fail(Exception):
    pass


class _Skip(Exception):
    pass


class _Report:
    def __init__(self, out):
        self.out, self.failed = out, False

    @contextlib.contextmanager
    def step(self, name):
        """One line: ok, FAIL or skip. The body sets d["detail"]; _Fail / _Skip or any sandbox error end it."""
        d = {}
        try:
            yield d
        except _Skip as e:
            print(f"skip  {name}: {e}", file=self.out)
        except (_Fail, SandboxGone, RuntimeError, ValueError, OSError) as e:
            self.failed = True
            print(f"FAIL  {name}: {e}", file=self.out)
        else:
            print(f"ok    {name}" + (f": {d['detail']}" if d.get("detail") else ""), file=self.out)


def _py(sb, code):
    return sb.exec(f"python3 -c '{code}'", timeout=60)


def run(host=None, image=None, runtime="runsc", out=sys.stdout):
    """Check docker, the runtime and what a sandbox can and can't do. Prints one line per check; True if none failed
    (a check that can't be made here, no python3 in the image or no internet, is skipped, not failed)."""
    rep = _Report(out)
    kw = dict(host=host, runtime=runtime, lifetime=300)  # lifetime: a crashed doctor leaves nothing behind
    with rep.step(f"docker runtime {runtime}") as d:
        info = Sandbox(host=host)._docker("info", "--format", "{{json .Runtimes}}|{{.ServerVersion}}")
        runtimes, _, version = info.stdout.strip().rpartition("|")
        if runtime not in json.loads(runtimes):
            raise _Fail(f"docker {version} has no runtime {runtime!r} (registered: {', '.join(json.loads(runtimes))}): install gVisor and `runsc install`")
        d["detail"] = f"registered in docker {version}"
    if rep.failed:  # no docker, or no runtime: every other check would only repeat that
        return False

    try:
        # a read-only mount needs a file on the docker host: /etc/hostname is on every Linux one
        box = create_sandbox(image, network="none", limits=Limits(disk="50m"), mounts={"/etc/hostname": "/probe/hostname"}, **kw)
    except (RuntimeError, ValueError, OSError) as e:
        rep.failed = True
        print(f"FAIL  starting a sandbox: {e}", file=out)
        return False
    with box as sb:
        with rep.step("gVisor, not plain runc") as d:
            r = sb.exec("dmesg 2>&1 | head -3")
            if "gvisor" not in r.stdout.lower():
                raise _Fail(f"dmesg doesn't say gVisor, so this is the host's kernel: {r.stdout.strip()[:120]!r}")
            d["detail"] = r.stdout.splitlines()[0].split("] ")[-1]
        with rep.step("network=none: no way out") as d:
            r = sb.exec("command -v bash >/dev/null || exit 127; timeout 5 bash -c 'echo > /dev/tcp/1.1.1.1/443'")
            if r.returncode == 127:
                raise _Skip("no bash in the image")
            if r.returncode == 0:
                raise _Fail("connected to 1.1.1.1:443")
        with rep.step("mounts=: read-only") as d:
            if sb.exec("echo x >> /probe/hostname").returncode == 0:
                raise _Fail("wrote to a mounted file")
        with rep.step("Limits(disk=): the root filesystem is capped") as d:
            r = sb.exec("dd if=/dev/zero of=/var/tmp/big bs=1M count=100 2>&1", timeout=60)  # /var/tmp: /tmp is RAM, not disk
            if r.returncode == 0:
                raise _Fail("wrote 100 MB past a 50m cap (an old runsc ignores the annotation)")
            d["detail"] = "stopped at 50m"
        python = sb.exec("command -v python3").returncode == 0

    with rep.step("Limits(memory=): going over it ends the sandbox, not the host") as d:
        with create_sandbox(image, network="none", limits=Limits(memory="128m"), **kw) as sb:
            try:
                r = sb.exec("dd if=/dev/zero of=/tmp/big bs=1M count=400 2>&1", timeout=60)  # /tmp is RAM, and counts
            except SandboxGone:
                d["detail"] = "killed at 128m"
            else:
                if r.returncode == 0:
                    raise _Fail("held 400 MB in a 128m sandbox")
                d["detail"] = "stopped at 128m"

    with rep.step("egress=: only the listed hosts") as d:
        if not python:
            raise _Skip("needs python3 in the image: try --image python:3.12-slim")
        with create_sandbox(image, egress=["example.com"], **kw) as sb:
            get = "import urllib.request as u; print(u.urlopen(\"http://%s/\", timeout=20).status)"
            if _py(sb, get % "example.com").stdout.strip() != "200":
                raise _Skip("example.com is not reachable from the docker host: no internet to test with")
            r = _py(sb, get % "example.org")
            if "403" not in r.stderr:
                raise _Fail(f"example.org, which is not listed, was not refused: {(r.stdout + r.stderr).strip()[-120:]!r}")
            r = _py(sb, "import socket; socket.create_connection((\"1.1.1.1\", 443), timeout=5)")
            if r.returncode == 0:
                raise _Fail("connected to 1.1.1.1 without the proxy")
    return not rep.failed
