"""Find out what a job reaches, run it under exactly that list, then try three variants from one snapshot.

    uv run python examples/12_learn_and_fork.py
"""
import os
import uuid

from agvisor import create_sandbox

host, image = os.environ.get("AGVISOR_HOST"), "python:3.12-slim"
JOB = "pip install --quiet --no-cache-dir --target /workspace/lib six && PYTHONPATH=/workspace/lib python -c 'import six; print(six.__version__)'"

# 1. run it open: `*` lets every public host through and writes down where the job went
with create_sandbox(image, host=host, egress=["*"], lifetime=600) as sb:
    print("open run:", sb.exec(JOB, timeout=120).stdout.strip())
    seen = sb.egress_seen()
print("it reached:", seen)

# 2. the same job under that list: it works, and anything else is refused
with create_sandbox(image, host=host, egress=seen, lifetime=600) as sb:
    r = sb.exec(JOB, timeout=120)
    print("under the list:", "ok" if r.returncode == 0 else r.stderr)
    other = sb.exec("python -c 'import urllib.request as u; u.urlopen(\"https://example.com\", timeout=15)'", timeout=60)
    assert r.returncode == 0 and other.returncode != 0, "the list should let the job through and nothing else"
    print("refused:", sb.egress_denied())

# 3. one starting point, three tries: each fork is its own sandbox with a copy of /workspace as it was at the snapshot
name = f"ex12-{uuid.uuid4().hex[:6]}"
with create_sandbox(image, host=host, name=name, network="none", hardened=True) as base:
    base.exec("echo 'x = 1' > conf.py")
    base.snapshot("start")
    tries = [base.fork("start") for _ in range(3)]
    try:
        for i, t in enumerate(tries):
            t.exec(f"echo 'x = {i * 10}' > conf.py")
        results = [t.exec("python -c 'import conf; print(conf.x)'").stdout.strip() for t in tries]
        print("three forks:", results, "| the parent still has:", base.exec("cat conf.py").stdout.strip())
        assert results == ["0", "10", "20"] and base.exec("cat conf.py").stdout.strip() == "x = 1"
    finally:
        for t in tries:
            t.delete()
        base.delete()
