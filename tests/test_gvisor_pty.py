"""Needs a docker host with real gVisor (the `gvisor` job in ci.yml has it): a terminal under runsc is a pty the sandbox's
shell owns, which only a real container can check (size, Ctrl-C, the exit code, hanging up).

    AGVISOR_HOST=ssh://user@vm AGVISOR_IMAGE=python:3.12-slim uv run python tests/test_gvisor_pty.py

AGVISOR_HOST unset -> docker on this machine. AGVISOR_IMAGE: Debian/Ubuntu-based with bash, already on that host.
"""
import os
import time

from agvisor import create_sandbox

kw = dict(image=os.environ.get("AGVISOR_IMAGE"), host=os.environ.get("AGVISOR_HOST"), network="none")


def until(t, want, secs=60):
    buf, end = b"", time.monotonic() + secs
    while want not in buf and time.monotonic() < end:
        buf += t.read(0.5)
    assert want in buf, f"never saw {want!r}: {buf!r}"
    return buf


def sleepers(sb):  # processes called `sleep` (the sandbox's own PID 1 is one)
    return int(sb.exec("n=0; for p in /proc/[0-9]*; do [ \"$(cat $p/comm 2>/dev/null)\" = sleep ] && n=$((n+1)); done; echo $n").stdout)


with create_sandbox(lifetime=600, **kw) as sb:
    assert sb.exec("[ -t 0 ] || echo no-tty").stdout.strip() == "no-tty"  # exec() has no terminal: that is what pty() is for

    with sb.pty(size=(30, 100)) as t:  # the interactive shell: line editing, size, TERM, exit code
        t.write("echo M$((6*7))M; echo S=$(stty size); echo T=$TERM; echo TTY=$([ -t 0 ] && [ -t 2 ] && echo yes)\n")  # not the echoed line itself; stdout is a pipe inside $( )
        out = until(t, b"TTY=yes")
        assert b"M42M" in out and b"S=30 100" in out and b"T=xterm-256color" in out, out
        t.resize(50, 132)
        t.write("echo S=$(stty size)\n")
        until(t, b"S=50 132")
        t.write("sleep 100\n")  # Ctrl-C reaches the foreground program, not the shell
        time.sleep(1)
        t.write("\x03")
        t.write("echo AFTER$((1+1))\n")
        until(t, b"AFTER2")
        t.write("exit 7\n")
        assert t.wait(timeout=30) == 7 and t.poll() == 7

    with sb.pty("echo $FOO; pwd; read x; echo got-$x", env={"FOO": "bar"}, cwd="/tmp") as t:  # a command, env and cwd
        until(t, b"/tmp")
        t.write("ok\n")
        assert t.wait(timeout=30) == 0
    seen = []
    with sb.pty("echo from-the-command; exit 3") as t:
        assert t.wait(timeout=30, on_output=seen.append) == 3 and b"from-the-command" in b"".join(seen)

    base = sleepers(sb)
    t = sb.pty("sleep 300; echo never")  # kill() hangs up: the program inside goes too, not just our end
    time.sleep(1)
    assert sleepers(sb) == base + 1
    t.kill()
    assert t.poll() is not None and sleepers(sb) == base
    t.close()

    t = sb.pty("trap '' HUP; sleep 300")  # ignores HUP: force= is KILL
    time.sleep(1)
    t.kill(force=True)
    assert t.poll() is not None and sleepers(sb) == base
    t.close()

print("ok")
