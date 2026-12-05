"""Records the runs that the landing page's demo replays. Needs a docker host with real gVisor and internet (the ci.yml `gvisor` job has both).

    uv run python site/demo/record.py > recording.txt     # then: grep '^RESULT ' recording.txt | sed 's/^RESULT //' > runs.jsonl

Every run is real: it makes a sandbox with the stated limits, runs a script in it, and writes down each line of output with the
second it arrived. Nothing is invented or edited; the page only replays these lines. One `RESULT <json>` line per run, and one `META`.
"""
import json
import os
import shlex
import subprocess
import sys
import time
import uuid

from agvisor import Limits, SandboxGone, create_sandbox

host, image = os.environ.get("AGVISOR_HOST"), os.environ.get("AGVISOR_IMAGE", "python:3.12-slim")


class Run:
    def __init__(self, id, scenario, script=None, **params):
        self.id, self.scenario, self.script, self.params = id, scenario, script, params
        self.events, self.t0, self.buf, self.detail = [], time.monotonic(), "", None

    def say(self, text):
        self.events.append([round(time.monotonic() - self.t0, 2), text])

    def feed(self, chunk):  # the sandbox's output, line by line, as it arrives
        self.buf += chunk
        *lines, self.buf = self.buf.split("\n")
        for line in lines:
            self.say(line)

    def done(self, outcome):
        if self.buf:
            self.say(self.buf)
        print("RESULT " + json.dumps({"id": self.id, "scenario": self.scenario, "params": self.params, "script": self.script, "events": self.events,
                                      "outcome": outcome, "detail": self.detail, "seconds": round(time.monotonic() - self.t0, 2)}), flush=True)


def sandbox(**kw):
    opts = {} if "egress" in kw else {"network": "none"}  # egress= makes a network of its own
    return create_sandbox(image, host=host, lifetime=600, **{**opts, **kw})


FAILED = []


class attempt:
    """One scenario: if it breaks, say so and go on, so a single bug doesn't cost the rest of the recording."""

    def __init__(self, run):
        self.run = run

    def __enter__(self):
        return self

    def __exit__(self, kind, err, _):
        if err:
            print(f"FAILED {self.run.id}: {err!r}", flush=True)
            FAILED.append(self.run.id)
        return bool(err)


def exec_run(run, sb, cmd, timeout=90):
    """sb.exec with the output going to `run`; the outcome is the exit code, or SandboxGone's own words."""
    try:
        r = sb.exec(cmd, timeout=timeout, on_output=run.feed)
        return f"exit {r.returncode}"
    except SandboxGone as e:
        run.detail = str(e).strip()  # docker's and runsc's own words: long, so the page keeps them behind a click
        run.say("exec() raised SandboxGone: the sandbox was ended")
        return "SandboxGone"


# 1. memory: 128 MiB at a time, until the sandbox ends or 1.5 GiB are held
MEMORY = ("import sys\nheld = []\nfor i in range(1, 13):\n    held.append(bytearray(b'\\x01') * (128 * 2**20))\n"
          "    print(f'holding {i * 128} MiB', flush=True)\nprint('done: 1536 MiB held')")
for mem in ("256m", "512m", "1g", "2g"):
    run = Run(f"memory-{mem}", "memory", MEMORY, memory=mem)
    with attempt(run), sandbox(limits=Limits(memory=mem)) as sb:
        run.done(exec_run(run, sb, f"python3 -c {shlex.quote(MEMORY)}"))

# 2. processes: start `sleep`s until something gives
PIDS = ("import subprocess\nprocs = []\ntry:\n    while True:\n        procs.append(subprocess.Popen(['sleep', '300']))\n"
        "        if len(procs) % 8 == 0:\n            print(f'{len(procs)} processes running', flush=True)\n"
        "except OSError as e:\n    print(f'could not start process {len(procs) + 1}: {e}', flush=True)")
for pids in (64, 256, 512):
    run = Run(f"pids-{pids}", "pids", PIDS, pids=pids)
    with attempt(run), sandbox(limits=Limits(pids=pids)) as sb:
        run.done(exec_run(run, sb, f"python3 -c {shlex.quote(PIDS)}"))

# 3. cpu: four busy loops, and what the sandbox's own meter says
CPU = "for i in 1 2 3 4; do (while :; do :; done) & done; wait"
for cpus in (1, 2, 4):
    run = Run(f"cpu-{cpus}", "cpu", CPU, cpus=cpus)
    with attempt(run), sandbox(limits=Limits(cpus=cpus)) as sb:
        job = sb.spawn(CPU, timeout=60)
        run.say("started 4 busy loops")
        time.sleep(6)
        for _ in range(3):
            run.say(f"cpu {sb.stats()['cpu']:.0f}%   (limit: {cpus} core{'s' if cpus > 1 else ''} = {cpus * 100}%)")
            time.sleep(3)
        job.kill(force=True)
        run.done("measured")

# 4. network: the same script under three settings
NET = r'''
import subprocess, sys, urllib.request as u
for label, url in (("pypi.org", "https://pypi.org/simple/six/"), ("example.com", "https://example.com/"),
                   ("169.254.169.254 (cloud metadata)", "http://169.254.169.254/latest/meta-data/")):
    try:
        print(f"{label:<34} {u.urlopen(url, timeout=10).status}", flush=True)
    except Exception as e:
        print(f"{label:<34} blocked: {str(getattr(e, 'reason', e))[:70]}", flush=True)
r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--retries", "0", "--timeout", "10", "--target", "/tmp/t", "six"],
                   capture_output=True, text=True)
print(f"{'pip install six':<34} {'ok' if r.returncode == 0 else 'failed'}", flush=True)
'''
for mode, kw in (("none", {"network": "none"}), ("allowlist", {"egress": ["pypi.org", "files.pythonhosted.org"]}), ("learn", {"egress": ["*"]})):
    run = Run(f"network-{mode}", "network", NET, network=mode)
    with attempt(run), sandbox(**kw) as sb:
        sb.put("/tmp/net.py", NET.encode())
        outcome = exec_run(run, sb, "python3 /tmp/net.py", timeout=120)
        if mode == "allowlist":
            run.say("refused by the proxy: " + (", ".join(sb.egress_denied()) or "nothing"))
        elif mode == "learn":
            run.say("reached: " + ", ".join(sb.egress_seen()))
            run.say("refused:  " + (", ".join(sb.egress_denied()) or "nothing"))
        run.done(outcome)

# 5. privileges: what root inside can still do
PROBE = r'''
import ctypes, os
for l in open("/proc/self/status"):
    if l.startswith("CapBnd"):
        print("capabilities     ", l.split()[1], flush=True)
print("no_new_privs     ", ctypes.CDLL(None).prctl(39, 0, 0, 0, 0), flush=True)
for name, call in (("chown to uid 1000 ", lambda: os.chown("/tmp", 1000, 1000)), ("setuid(1000)       ", lambda: os.setuid(1000))):
    try:
        call()
        print(name, "allowed", flush=True)
    except PermissionError as e:
        print(name, "denied:", e.strerror, flush=True)
'''
for hardened in (False, True):
    run = Run(f"privileges-{'hardened' if hardened else 'default'}", "privileges", PROBE, hardened=hardened)
    with attempt(run), sandbox(hardened=hardened) as sb:
        sb.put("/tmp/probe.py", PROBE.encode())
        run.done(exec_run(run, sb, "python3 /tmp/probe.py"))

# 6. fork: one snapshot, three tries
TRAIN = "import sys\nlr = float(sys.argv[1])\nx = 0.0\nfor _ in range(20):\n    x -= lr * 2 * (x - 3)\nprint(f'lr={lr}: x={x:.4f} loss={(x - 3) ** 2:.2e}')\n"
run = Run("fork", "fork", TRAIN)


def fork_demo():
    base = create_sandbox(image, host=host, name=f"demo-{uuid.uuid4().hex[:6]}", network="none", lifetime=600)
    kids = []
    try:
        base.put("/workspace/train.py", TRAIN.encode())
        run.say("base: train.py written to /workspace")
        base.snapshot("ready")
        run.say("base: snapshot 'ready'")
        results = []
        for lr in (0.01, 0.1, 0.5):
            t = time.monotonic()
            kid = base.fork("ready")
            kids.append(kid)
            run.say(f"fork {len(kids)}: started in {time.monotonic() - t:.1f} s ({kid.name.removeprefix('agvisor-')})")
            out = kid.exec(f"python3 train.py {lr}").stdout.strip()
            run.say(f"fork {len(kids)}: {out}")
            results.append((float(out.split("loss=")[1]), lr))
        run.say(f"best: lr={min(results)[1]}")
        run.say("base is unchanged: " + base.exec("ls /workspace").stdout.split()[0] + " only")
        run.done("done")
    finally:
        for k in kids:
            k.delete()
        base.delete()


with attempt(run):
    fork_demo()

try:
    runsc = subprocess.run(["runsc", "--version"], capture_output=True, text=True).stdout.split("\n")[0]
except OSError:  # not on this machine's PATH: the docker host has it
    runsc = None
print("META " + json.dumps({"runsc": runsc,
                            "image": image, "run": os.environ.get("GITHUB_RUN_ID"), "repository": os.environ.get("GITHUB_REPOSITORY"),
                            "sha": os.environ.get("GITHUB_SHA"), "date": time.strftime("%Y-%m-%d", time.gmtime())}), flush=True)
sys.exit(1 if FAILED else 0)
