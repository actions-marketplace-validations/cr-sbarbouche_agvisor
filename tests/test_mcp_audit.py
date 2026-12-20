"""AGVISOR_LOG through the real mcp library, in one process, with a fake sandbox: no docker needed.

    uv run --extra mcp python tests/test_mcp_audit.py

The tools are registered the way main() does it (m._audited around each), and called through an in-memory mcp Client.
"""
import asyncio
import contextlib
import io
import json
import logging
import os
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest import mock

from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from agvisor import mcp_server as m


class Box:  # stands in for a Sandbox
    name, idle_ttl, host = "agvisor-abc123", 600, None
    fail = False

    def exec(self, cmd, *, timeout, on_output):
        if self.fail:
            raise RuntimeError("docker is down")
        return subprocess.CompletedProcess([], 3, "out\n", "")

    def put(self, path, data, timeout=None):
        pass

    def python(self, code, *, timeout, restart, context=None):
        return subprocess.CompletedProcess([], 0, "2\n", "")

    def stop(self):
        pass


def server(audited=True):
    app = MCPServer("t")
    for fn in m._tools():
        app.tool()(m._audited(fn) if audited else fn)
    return app


def env(**kw):
    return mock.patch.dict(os.environ, {f"AGVISOR_{k}": v for k, v in kw.items()})


async def call(c, tool, **args):
    r = await c.call_tool(tool, args)
    return "".join(b.text for b in r.content), r.is_error


async def main(log):
    box = Box()
    m._sb = None
    with mock.patch.object(m, "create_sandbox", lambda *a, **kw: box), env(LOG=log, IDLE_TTL="600"):
        # the audited tools are the same tools: same names, same schemas, same descriptions
        async with Client(server(audited=False)) as plain, Client(server()) as c:
            a, b = (await plain.list_tools()).tools, (await c.list_tools()).tools
            assert [t.name for t in a] == [t.name for t in b] and len(a) == 11
            for x, y in zip(a, b):
                assert x.input_schema == y.input_schema and x.description == y.description and x.output_schema == y.output_schema, x.name
            assert {"command": {"type": "string"}} .items() <= {k: {"type": v["type"]} for k, v in b[0].input_schema["properties"].items()}.items()

            out, err = await call(c, "run", command="echo hi", timeout=30)
            assert out == "out\n\n[exit 3]" and not err  # the agent gets exactly what it got without the log
            await call(c, "write_file", path="/tmp/a.txt", content="x" * 5000)
            await call(c, "python", code="1 + 1")
            box.fail = True
            logging.disable(logging.CRITICAL)  # the server logs the failure we cause on purpose
            out, err = await call(c, "run", command="boom")  # an exception: logged, and still raised to the client
            logging.disable(logging.NOTSET)
            assert err
            box.fail = False
            await call(c, "reset")

    lines = [json.loads(l) for l in Path(log).read_text().splitlines()]
    assert [l.get("tool") or l["event"] for l in lines] == ["sandbox_created", "run", "write_file", "python", "run", "reset"], lines
    created, run, write, py, boom, reset = lines
    assert created["sandbox"] == "agvisor-abc123"
    assert run["args"] == {"command": "echo hi", "timeout": 30} and run["exit"] == 3 and run["result"] == "out\n\n[exit 3]"
    assert run["sandbox"] == "agvisor-abc123" and isinstance(run["seconds"], float) and run["time"].endswith("+00:00")
    assert len(write["args"]["content"]) < 2100 and write["args"]["content"].endswith("...[+3000 chars]") and write["args"]["path"] == "/tmp/a.txt"
    assert py["args"] == {"code": "1 + 1", "timeout": 60, "restart": False, "context": ""}  # defaults are recorded: what really ran
    assert py["result"] == "2\n" and py["exit"] is None and "error" not in py
    assert boom["error"] == "RuntimeError: docker is down" and "result" not in boom and boom["args"]["command"] == "boom"
    assert reset["tool"] == "reset" and reset["args"] == {}
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o600  # yours alone: it holds what the agent ran


def test_log_basics(d):
    log = os.path.join(d, "basics.jsonl")
    m._sb = None

    @m._audited
    def tool(text: str, n: int = 2) -> str:
        """doc"""
        return text * n + ("\n[exit 7; next offset 4]" if text == "j" else "")

    assert tool.__name__ == "tool" and tool.__doc__ == "doc" and tool.__wrapped__("a") == "aa"
    with env(LOG=""):  # not set: the function itself runs, nothing is written
        assert tool("a") == "aa" and not os.path.exists(log)
    with env(LOG=log):
        assert tool("a", n=3) == "aaa" and tool("j")
        long = tool("y" * 400, 1)
    lines = [json.loads(l) for l in Path(log).read_text().splitlines()]
    assert [l["args"] for l in lines] == [{"text": "a", "n": 3}, {"text": "j", "n": 2}, {"text": "y" * 400, "n": 1}]
    assert lines[1]["exit"] == 7 and lines[0]["exit"] is None  # `[exit N; next offset M]` of job_output too
    assert lines[2]["result"].endswith("...[+100 chars]") and len(long) == 400  # the log is cut, the answer is not
    with env(LOG=log):
        tool("é€")
    assert json.loads(Path(log).read_text().splitlines()[-1])["args"]["text"] == "é€"  # not \u-escaped: readable

    # a bad call (wrong arguments) is the caller's TypeError, and is logged like any other failure
    with env(LOG=log):
        try:
            tool()
        except TypeError:
            pass
        else:
            raise AssertionError("missing argument")

    # threads: lines never interleave
    log2 = os.path.join(d, "threads.jsonl")
    with env(LOG=log2):
        ts = [threading.Thread(target=lambda i=i: [tool(str(i) * 50) for _ in range(20)]) for i in range(10)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    rows = Path(log2).read_text().splitlines()
    assert len(rows) == 200 and all(json.loads(r)["tool"] == "tool" for r in rows)


def test_log_unwritable(d):
    m._log_failed = False
    bad = os.path.join(d, "no", "such", "dir", "x.jsonl")
    box = Box()
    m._sb = None
    err = io.StringIO()
    with mock.patch.object(m, "create_sandbox", lambda *a, **kw: box), env(LOG=bad), contextlib.redirect_stderr(err):
        assert m._audited(m.run)("x") == "out\n\n[exit 3]"  # the tool call works; the disk is the log's problem
        m._audited(m.run)("y")
    assert err.getvalue().count("cannot write AGVISOR_LOG") == 1  # said once, on stderr (stdout is the protocol)
    m._sb = None
    for path in (bad, d):  # a directory is no file either
        with env(LOG=path):
            try:
                m._check_log()
            except SystemExit as e:
                assert "AGVISOR_LOG" in str(e)
            else:
                raise AssertionError(f"accepted {path}")
    ok = os.path.join(d, "ok.jsonl")
    with env(LOG=ok):
        m._check_log()
    assert os.path.exists(ok) and stat.S_IMODE(os.stat(ok).st_mode) == 0o600
    with env(LOG=""):
        m._check_log()  # unset: nothing to check


def test_config_and_tools(d):
    secret = "Bearer sk-SECRET-VALUE"
    keys = dict(INJECT=json.dumps({"api.x.com": {"Authorization": secret}}), ENV=json.dumps({"API_TOKEN": "tok-SECRET-VALUE", "MODE": "ci"}),
                MOUNTS=f"{d}:/data", EGRESS="pypi.org", NAME="proj", IMAGE="python:3.12-slim", CPUS="1", MEMORY="1g")
    with env(**keys):
        cfg = m._config()
        text = json.dumps(cfg)
        assert "SECRET-VALUE" not in text and "sk-" not in text  # names and hosts, never values
        assert cfg["inject_hosts"] == ["api.x.com"] and cfg["env_names"] == ["API_TOKEN", "MODE"] and cfg["mounts"] == {d: "/data"}
        assert cfg["egress"] == ["pypi.org"] and cfg["network"] is None and cfg["name"] == "proj" and cfg["image"] == "python:3.12-slim"
        assert cfg["cpus"] == 1.0 and cfg["memory"] == "1g" and cfg["idle_ttl"] == 600 and cfg["pid"] == os.getpid()
    with env(NETWORK="bridge", PORTS="8000"):
        assert m._config()["network"] == "bridge" and m._config()["ports"] == [8000]
    base = ["run", "write_file", "read_file", "edit_file", "python", "list_files", "start_job", "job_output", "kill_job", "reset", "stats"]
    for k in [k for k in os.environ if k.startswith("AGVISOR_")]:
        os.environ.pop(k)
    assert [f.__name__ for f in m._tools()] == base
    with env(EGRESS="pypi.org"):
        assert [f.__name__ for f in m._tools()] == base + ["egress_blocked"]
    with env(NAME="p"):
        assert [f.__name__ for f in m._tools()] == base + ["snapshot", "restore", "list_snapshots", "delete_snapshot"]
    with env(NETWORK="bridge", PORTS="8000"):
        assert [f.__name__ for f in m._tools()] == base + ["port"]


async def test_call_budget(d):
    log = os.path.join(d, "budget.jsonl")
    box = Box()
    m._sb = None
    app = MCPServer("t")
    for fn in m._tools():
        app.tool()(m._audited(m._budgeted(fn)))  # as main() registers them
    with mock.patch.object(m, "create_sandbox", lambda *a, **kw: box), env(LOG=log, IDLE_TTL="600", MAX_CALLS="3"):
        m._calls = 0
        async with Client(app) as c:
            assert not (await call(c, "run", command="a"))[1] and not (await call(c, "python", code="1 + 1"))[1]  # any tool counts
            box.fail = True
            logging.disable(logging.CRITICAL)
            assert (await call(c, "run", command="b"))[1]  # a call that fails counts too
            logging.disable(logging.NOTSET)
            box.fail = False
            for tool, args in (("run", {"command": "c"}), ("read_file", {"path": "/x"}), ("reset", {})):
                out, err = await call(c, tool, **args)
                assert err and "budget of 3 tool calls is used up" in out and "AGVISOR_MAX_CALLS" in out, (tool, out)  # an error, not a result
            assert m._calls == 3  # refusals don't count
    assert [l.get("tool") for l in map(json.loads, Path(log).read_text().splitlines())].count("run") == 3  # the refusals are in the log
    last = json.loads(Path(log).read_text().splitlines()[-1])
    assert last["tool"] == "reset" and "budget of 3" in last["error"], last

    # threads: exactly `cap` calls get through
    m._calls, done = 0, []
    wrapped = m._budgeted(lambda: done.append(1))
    with env(MAX_CALLS="50"):
        def hammer():
            for _ in range(20):
                try:
                    wrapped()
                except ToolError:
                    pass
        ts = [threading.Thread(target=hammer) for _ in range(10)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert len(done) == 50 and m._calls == 50

    # no cap: the function itself runs, and nothing is counted
    m._calls = 0
    with env(MAX_CALLS=""):
        for _ in range(5):
            wrapped()
        assert m._calls == 0 and m._max_calls() is None and m._config()["max_calls"] is None
    with env(MAX_CALLS="7"):
        assert m._max_calls() == 7 and m._config()["max_calls"] == 7
    for bad in ("0", "-1", "ten", "1.5"):
        with env(MAX_CALLS=bad):
            try:
                m._max_calls()
            except SystemExit as e:
                assert "AGVISOR_MAX_CALLS" in str(e)
            else:
                raise AssertionError(f"accepted {bad!r}")


with tempfile.TemporaryDirectory() as d:
    for k in [k for k in os.environ if k.startswith("AGVISOR_")]:
        os.environ.pop(k)
    asyncio.run(main(os.path.join(d, "audit.jsonl")))
    test_log_basics(d)
    test_log_unwritable(d)
    test_config_and_tools(d)
    asyncio.run(test_call_budget(d))
print("ok")
