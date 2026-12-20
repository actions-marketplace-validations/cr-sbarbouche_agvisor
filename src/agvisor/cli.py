"""agvisor ls | rm | prune | exec | shell | put | get | pause | resume | renew | allow | deny | egress | run | doctor: look at, clean up, poke, feed and park the sandboxes on a docker host, or run one command in a fresh one."""
import argparse
import os
import shlex
import sys
import tarfile
from pathlib import Path
from datetime import datetime, timezone

from . import doctor
from .limits import Limits
from .sandbox import SandboxGone, create_sandbox, list_sandboxes, prune_egress


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", help="docker host, e.g. ssh://user@vm (default: local docker / $DOCKER_HOST)")
    common.add_argument("--owner", help="only this owner's sandboxes")
    p = argparse.ArgumentParser(prog="agvisor", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("ls", parents=[common], help="list sandboxes: name, state, owner, created")
    ls.add_argument("--meta", action="append", default=[], metavar="KEY=VALUE", help="only sandboxes whose metadata has this pair, repeatable")
    ls.add_argument("--state", choices=["running", "paused", "stopped"], help="only sandboxes in this state")
    rm = sub.add_parser("rm", parents=[common], help="remove sandboxes by name and/or age; a named one keeps its files")
    rm.add_argument("names", nargs="*", help="as printed by `ls`")
    rm.add_argument("--older-than", type=int, metavar="SECONDS", help="only those created longer ago than this")
    rm.add_argument("--data", action="store_true", help="also erase the files and snapshots of named sandboxes")
    sub.add_parser("prune", parents=[common], help="remove the proxies and networks that expired egress= sandboxes left behind")
    ex = sub.add_parser("exec", parents=[common], help="run a shell command in a running sandbox")
    ex.add_argument("name")
    ex.add_argument("command", nargs="+", help="joined with spaces and run by `sh -c`")
    ex.add_argument("--timeout", type=int, default=120)
    ex.add_argument("--env", action="append", default=[], metavar="NAME[=VALUE]", help="a variable for this command, repeatable; without =VALUE it is taken from your own environment")
    ex.add_argument("--cwd", help="absolute directory to start in")
    sub.add_parser("shell", parents=[common], help="open an interactive terminal in a running sandbox (bash, else sh; Ctrl-D leaves)").add_argument("name")
    put = sub.add_parser("put", parents=[common], help="copy a local file or directory into a running sandbox")
    put.add_argument("name")
    put.add_argument("local")
    put.add_argument("remote", help="the file's new path (or the directory to copy into) inside")
    get = sub.add_parser("get", parents=[common], help="copy a file or directory out of a running sandbox")
    get.add_argument("name")
    get.add_argument("remote")
    get.add_argument("local", help="a file or a directory here (replaced / merged into)")
    get.add_argument("--max-bytes", type=int, help="refuse more than this (default 10 MB for a file, 50 MB for a directory)")
    for verb, what in (("allow", "let a running egress= sandbox reach more hosts, at once"), ("deny", "shut hosts out of a running egress= sandbox, at once")):
        v = sub.add_parser(verb, parents=[common], help=what)
        v.add_argument("name")
        v.add_argument("entries", nargs="+", help="host, *.host, an IPv4 address or network, each with an optional :port")
    eg = sub.add_parser("egress", parents=[common], help="the rules of a running egress= sandbox, one per line (a leading ! is a deny)")
    eg.add_argument("name")
    which = eg.add_mutually_exclusive_group()
    which.add_argument("--denied", action="store_true", help="instead: what it tried to reach and was refused, as host:port")
    which.add_argument("--seen", action="store_true", help="instead: where it connected to, as host:port: an allowlist for the same code")
    sub.add_parser("pause", parents=[common], help="freeze a running sandbox (no CPU; memory stays held) until `resume`").add_argument("name")
    sub.add_parser("resume", parents=[common], help="unfreeze a paused sandbox").add_argument("name")
    rn = sub.add_parser("renew", parents=[common], help="make a renewable sandbox expire SECONDS from now (create_sandbox(lifetime=, renewable=True))")
    rn.add_argument("name")
    rn.add_argument("seconds", type=int)
    dr = sub.add_parser("doctor", help="check on a docker host, from inside throwaway sandboxes, that gVisor, network=none, mounts, limits and egress= hold")
    dr.add_argument("--host", help="docker host, e.g. ssh://user@vm (default: local docker / $DOCKER_HOST)")
    dr.add_argument("--image", help="a Debian/Ubuntu-based image (default ubuntu:24.04); the egress= check needs python3 in it")
    dr.add_argument("--runtime", default="runsc", help="the docker runtime to check (default runsc)")
    r = sub.add_parser("run", help="make a sandbox, run one command in it, remove it: exits with the command's code (a CI step)")
    r.add_argument("image")
    r.add_argument("command", nargs="+", help="joined with spaces and run by `sh -c`; put it after --")
    r.add_argument("--host", help="docker host, e.g. ssh://user@vm (default: local docker / $DOCKER_HOST)")
    r.add_argument("--cpus", type=float, default=2.0)
    r.add_argument("--memory", default="2g")
    r.add_argument("--pids", type=int, default=512)
    r.add_argument("--timeout", type=int, default=600, help="seconds for the command")
    r.add_argument("--env", action="append", default=[], metavar="NAME[=VALUE]",
                   help="a variable for the sandbox, repeatable; without =VALUE it is taken from your own environment")
    r.add_argument("--egress", action="append", default=[], metavar="HOST", help="allowlist entry, repeatable; none = open network")
    r.add_argument("--learn", action="store_true",
                   help="egress=['*'] (open to public hosts, logged), then print the hosts the command reached as host:port: the --egress list for next time")
    r.add_argument("--hardened", action="store_true", help="drop every Linux capability and forbid gaining one (no apt-get, no chown to another user)")
    r.add_argument("--inject", action="append", default=[], metavar="HOST:HEADER=ENVVAR",
                   help="send HEADER to HOST with the value of $ENVVAR, which the sandbox never sees; repeatable")
    r.add_argument("--put", action="append", default=[], metavar="LOCAL:REMOTE", help="copy a local directory in before the command")
    r.add_argument("--mount", action="append", default=[], metavar="HOSTPATH:REMOTE",
                   help="show a path of the docker host inside, read-only and without copying it; repeatable")
    r.add_argument("--get", action="append", default=[], metavar="REMOTE:LOCAL", help="copy a directory out after it, even if it failed")
    a = p.parse_args(argv)

    if a.cmd == "run":
        return _run(p, a)
    if a.cmd == "doctor":
        return 0 if doctor.run(a.host, a.image, a.runtime) else 1
    if a.cmd == "prune":
        prune_egress(a.host)
        return 0
    meta = {}
    if a.cmd == "ls":
        for spec in a.meta:
            k, eq, v = spec.partition("=")
            if not (eq and k and v):
                p.error(f"--meta {spec!r}: expected KEY=VALUE")
            meta[k] = v
    try:
        boxes = list_sandboxes(a.host, owner=a.owner, **({"metadata": meta or None, "state": a.state} if a.cmd == "ls" else {}))
    except ValueError as e:
        p.error(str(e))
    if a.cmd == "ls":
        for sb in boxes:
            print(sb.name, "paused" if sb._paused else "running" if sb._running else "stopped", sb.owner or "-", sb.created.isoformat(), sep="\t")
        return 0
    missing = [n for n in (a.names if a.cmd == "rm" else [a.name]) if n not in {sb.name for sb in boxes}]
    if missing:
        p.error(f"no such sandbox: {', '.join(missing)}")
    if a.cmd == "rm":
        if not a.names and a.older_than is None:
            p.error("give names and/or --older-than")  # never a bare "remove everything"
        now = datetime.now(timezone.utc)
        for sb in boxes:
            if (not a.names or sb.name in a.names) and (a.older_than is None or (now - sb.created).total_seconds() > a.older_than):
                sb.delete() if a.data else sb.stop()
                print("removed", sb.name)
        return 0
    sb = next(sb for sb in boxes if sb.name == a.name)
    if not sb._running:
        p.error(f"{sb.name} is not running")
    kw = {"max_bytes": a.max_bytes} if a.cmd == "get" and a.max_bytes else {}
    try:  # ponytail: a handle from list_sandboxes() doesn't know idle_ttl, so none of these count as activity
        if a.cmd == "put":
            if Path(a.local).is_dir():
                sb.put_dir(a.local, a.remote)
            else:
                sb.put(a.remote, Path(a.local).read_bytes())
        elif a.cmd == "get":
            if sb.exec(f"[ -d {shlex.quote(a.remote)} ]").returncode == 0:
                skipped = sb.get_dir(a.remote, a.local, **kw)
                if skipped:
                    print(f"left out {len(skipped)} link(s) that point outside: {', '.join(skipped[:5])}", file=sys.stderr)
            else:
                Path(a.local).write_bytes(sb.get(a.remote, **kw))
        elif a.cmd in ("allow", "deny"):
            getattr(sb, a.cmd)(*a.entries)
        elif a.cmd == "egress":
            print(*(sb.egress_denied() if a.denied else sb.egress_seen() if a.seen else sb.egress_rules()), sep="\n")
            return 0
        elif a.cmd == "shell":  # ponytail: hands the terminal to docker; a Pty is for code that drives one
            os.execvp("docker", ["docker", *(["-H", a.host] if a.host else []), "exec", "-it", sb.name, "sh", "-c", _SHELL, "sh", os.environ.get("TERM") or "xterm-256color"])
        elif a.cmd == "pause":
            sb.pause()
        elif a.cmd == "resume":
            sb.resume()
        elif a.cmd == "renew":
            sb.renew(a.seconds)
        else:
            return sb.exec(" ".join(a.command), timeout=a.timeout, env=_env_args(p, a.env) or None, cwd=a.cwd,
                           on_output=lambda t: print(t, end="", flush=True)).returncode
    except (SandboxGone, RuntimeError, ValueError, OSError, tarfile.TarError) as e:  # OSError: a local path
        p.error(str(e))
    print("done")
    return 0


_SHELL = 'export TERM="$1"; command -v bash >/dev/null && exec bash; exec sh'  # docker would say TERM=xterm: pass on our own


def _env_args(p, specs):
    """NAME=VALUE, or NAME to take the value from our own environment (a secret on a command line shows up in `ps`)."""
    env = {}
    for spec in specs:
        name, eq, value = spec.partition("=")
        if not eq:
            if name not in os.environ:
                p.error(f"--env {spec!r}: ${name} is not set")
            value = os.environ[name]
        env[name] = value
    return env


def _run(p, a):
    if a.learn and a.egress:
        p.error("--learn is an egress rule of its own (*): don't combine it with --egress")
    mounts = {}
    for spec in a.mount:
        host, _, dest = spec.rpartition(":")
        if not (host and dest):
            p.error(f"--mount {spec!r}: expected HOSTPATH:REMOTE")
        mounts[host] = dest
    inject = {}
    for spec in a.inject:  # the value comes from the environment: a secret on a command line shows up in `ps` and in logs
        host, _, rest = spec.partition(":")
        header, _, var = rest.partition("=")
        if not (host and header and var):
            p.error(f"--inject {spec!r}: expected HOST:HEADER=ENVVAR")
        if var not in os.environ:
            p.error(f"--inject {spec!r}: ${var} is not set")
        inject.setdefault(host, {})[header] = os.environ[var]
    try:
        # lifetime: if this process is killed (a cancelled job) the sandbox still removes itself, on a VM that outlives the job
        with create_sandbox(a.image, host=a.host, limits=Limits(cpus=a.cpus, memory=a.memory, pids=a.pids),
                            egress=["*"] if a.learn else a.egress or None, inject=inject or None, env=_env_args(p, a.env) or None,
                            mounts=mounts or None, lifetime=a.timeout + 300, hardened=a.hardened) as sb:
            for spec in a.put:
                local, _, remote = spec.rpartition(":")
                sb.put_dir(local, remote)
            rc = sb.exec(" ".join(a.command), timeout=a.timeout, on_output=lambda t: print(t, end="", flush=True)).returncode
            for spec in a.get:  # a failed run's output is the one you want most; a missing directory doesn't change its code
                remote, _, local = spec.partition(":")
                try:
                    sb.get_dir(remote, local)
                except (SandboxGone, RuntimeError, ValueError, OSError, tarfile.TarError) as e:
                    print(f"agvisor: could not copy {remote} out: {e}", file=sys.stderr)
            if a.learn:  # what to give --egress next time
                seen = sb.egress_seen()
                print(f"agvisor: the command reached {len(seen)} host(s); as an allowlist:" if seen else "agvisor: the command reached no host", *seen, sep="\n", file=sys.stderr)
            return rc
    except (SandboxGone, RuntimeError, ValueError, OSError, tarfile.TarError) as e:
        p.error(str(e))
