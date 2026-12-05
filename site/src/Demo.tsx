import { useEffect, useMemo, useRef, useState } from 'react';
import { Play, RotateCcw } from 'lucide-react';
import { Code } from './code';
import recording from './demo-runs.json';

// The recording: every run in demo-runs.json was made by site/demo/record.py on a real gVisor (runsc), line by line with the
// second each line arrived. The page replays it; nothing here computes or invents output.
type Run = { id: string; scenario: string; script?: string; events: [number, string][]; outcome: string; detail?: string | null; seconds: number };
type Meta = { runsc: string | null; image: string; run: string | null; repository: string | null; sha: string | null; date: string | null };
const { meta, runs } = recording as unknown as { meta: Meta; runs: Record<string, Run> };

type Option = { value: string; label: string };
type Scenario = {
  id: string;
  label: string;
  file: string; // what the snippet calls the script that record.py ran
  ask: string;
  control?: { label: string; options: Option[] };
  runId: (v: string) => string;
  snippet: (v: string, host: string) => string;
  takeaway: (run: Run) => string;
};

const gap = (host: string) => (host ? `\n                    host="${host}",` : '');  // 20 spaces: lines up under `create_sandbox(`
const last = (run: Run, re: RegExp) => [...run.events].reverse().map((e) => e[1].match(re)).find(Boolean);
const gone = (run: Run) => run.outcome === 'SandboxGone';

const scenarios: Scenario[] = [
  {
    id: 'memory',
    label: 'Memory',
    file: 'hold_memory.py',
    ask: 'Code holds more and more memory. Where does the sandbox stop it?',
    control: { label: 'Memory limit', options: [{ value: '256m', label: '256 MB' }, { value: '512m', label: '512 MB' }, { value: '1g', label: '1 GB' }, { value: '2g', label: '2 GB' }] },
    runId: (v) => `memory-${v}`,
    snippet: (v, h) => `from agvisor import create_sandbox, Limits\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    limits=Limits(memory="${v}")) as sb:\n    sb.exec("python3 hold_memory.py")   # 128 MiB more each line, up to 1.5 GiB`,
    takeaway: (run) => {
      const m = last(run, /holding (\d+) MiB/);
      return gone(run)
        ? `After ${m ? m[1] + ' MiB' : 'its first allocation'} the next one went over the limit and the sandbox was ended; exec() raised SandboxGone. Only this sandbox went: the host kept running.`
        : 'The code stayed under its limit and finished. Pick a smaller limit to watch it get stopped.';
    },
  },
  {
    id: 'pids',
    label: 'Processes',
    file: 'start_processes.py',
    ask: 'Code starts processes without end. How many get to run?',
    control: { label: 'Process limit', options: [{ value: '64', label: '64' }, { value: '256', label: '256' }, { value: '512', label: '512' }] },
    runId: (v) => `pids-${v}`,
    snippet: (v, h) => `from agvisor import create_sandbox, Limits\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    limits=Limits(pids=${v})) as sb:\n    sb.exec("python3 start_processes.py")   # a sleep 300, again and again`,
    takeaway: (run) => {
      const n = last(run, /could not start process (\d+)/);
      return gone(run)
        ? 'Past the limit the sandbox was ended; exec() raised SandboxGone.'
        : `Process ${n ? n[1] : 'the next'} could not start ("Cannot allocate memory") and the sandbox stayed up. The limit also counts the sandbox's own threads, so fewer of yours fit than the number says.`;
    },
  },
  {
    id: 'cpu',
    label: 'CPU',
    file: 'busy_loops.sh',
    ask: 'Four loops want a whole core each. What does the sandbox get?',
    control: { label: 'CPU limit', options: [{ value: '1', label: '1 core' }, { value: '2', label: '2 cores' }, { value: '4', label: '4 cores' }] },
    runId: (v) => `cpu-${v}`,
    snippet: (v, h) => `from agvisor import create_sandbox, Limits\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    limits=Limits(cpus=${v})) as sb:\n    sb.spawn("sh busy_loops.sh")\n    print(sb.stats()["cpu"])   # percent of one core`,
    takeaway: (run) => {
      const c = run.events.map((e) => Number(e[1].match(/^cpu (\d+)%/)?.[1])).filter((n) => !Number.isNaN(n));
      const avg = c.length ? Math.round(c.reduce((a, b) => a + b, 0) / c.length) : null;
      return `Four loops wanted four cores. The sandbox measured about ${avg ?? '?'}% (100% is one core), held to the limit you set. The rest of the machine stays free.`;
    },
  },
  {
    id: 'network',
    label: 'Network',
    file: 'net.py',
    ask: 'The same script tries four things. What gets out?',
    control: { label: 'Network', options: [{ value: 'none', label: 'Off' }, { value: 'allowlist', label: 'Allowlist' }, { value: 'learn', label: 'Learn mode' }] },
    runId: (v) => `network-${v}`,
    snippet: (v, h) =>
      v === 'none'
        ? `from agvisor import create_sandbox\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    network="none") as sb:\n    sb.exec("python3 net.py")`
        : v === 'allowlist'
          ? `from agvisor import create_sandbox\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    egress=["pypi.org", "files.pythonhosted.org"]) as sb:\n    sb.exec("python3 net.py")\n    print(sb.egress_denied())   # what it was refused`
          : `from agvisor import create_sandbox\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    egress=["*"]) as sb:    # open to public hosts, and logged\n    sb.exec("python3 net.py")\n    print(sb.egress_seen())     # paste this in as egress=`,
    takeaway: (run) =>
      run.id.endsWith('none')
        ? 'No network at all: nothing resolves, nothing connects.'
        : run.id.endsWith('learn')
          ? 'Everything public got through and was written down; the cloud metadata address was still refused. The "reached" line is the allowlist for the same code.'
          : 'pip works, the rest is refused by the proxy, and egress_denied() lists what it asked for, so you can decide whether to allow it.',
  },
  {
    id: 'privileges',
    label: 'Privileges',
    file: 'probe.py',
    ask: 'Root inside tries to change an owner and switch user.',
    control: { label: 'Mode', options: [{ value: 'default', label: 'Default' }, { value: 'hardened', label: 'hardened=True' }] },
    runId: (v) => `privileges-${v}`,
    snippet: (v, h) => `from agvisor import create_sandbox\n\nwith create_sandbox("python:3.12-slim",${gap(h)}\n                    hardened=${v === 'hardened' ? 'True' : 'False'}) as sb:\n    sb.exec("python3 probe.py")`,
    takeaway: (run) =>
      run.id.endsWith('hardened')
        ? 'No capability left, no way to gain one: both calls are refused. gVisor was already underneath; this is a second layer.'
        : 'Root inside can still change an owner and switch user. Add hardened=True to take that away.',
  },
  {
    id: 'fork',
    label: 'Fork',
    file: 'train.py',
    ask: 'One snapshot, three tries. Does each fork start from the same place?',
    runId: () => 'fork',
    snippet: (_v, h) => `from agvisor import create_sandbox\n\nwith create_sandbox("python:3.12-slim", name="trial",${gap(h)}\n                    network="none") as base:\n    base.put("/workspace/train.py", source)\n    base.snapshot("ready")\n    tries = [base.fork("ready") for _ in range(3)]`,
    takeaway: (run) => {
      const b = last(run, /best: (lr=[\d.]+)/);
      return `Each fork is its own sandbox with a copy of /workspace as it was at the snapshot, and the base never saw the tries.${b ? ` Best of the three: ${b[1]}.` : ''}`;
    },
  },
];

const reduced = () => typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const cap = 1500; // ms: a longer wait in the recording is shortened here; the time stamps on the lines are the recorded ones

function tone(line: string) {
  if (/SandboxGone|blocked|denied|refused|failed|could not|Errno/i.test(line)) return 'is-bad';
  if (/\b(ok|allowed|200)\b/i.test(line)) return 'is-good';
  return undefined;
}

function Radios({ name, label, options, value, onChange }: { name: string; label: string; options: Option[]; value: string; onChange: (v: string) => void }) {
  return (
    <fieldset className="demo-field">
      <legend>{label}</legend>
      <div className="demo-seg">
        {options.map((o) => (
          <span key={o.value}>
            <input type="radio" name={name} id={`${name}-${o.value}`} value={o.value} checked={value === o.value} onChange={() => onChange(o.value)} data-testid={`${name}-${o.value}`} />
            <label htmlFor={`${name}-${o.value}`}>{o.label}</label>
          </span>
        ))}
      </div>
    </fieldset>
  );
}

const sshHost = /^ssh:\/\/[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(:\d{1,5})?$/;

export function Demo() {
  const [scenarioId, setScenarioId] = useState('memory');
  const [values, setValues] = useState<Record<string, string>>({ memory: '512m', pids: '256', cpu: '2', network: 'allowlist', privileges: 'hardened' });
  const [remote, setRemote] = useState(false);
  const [vm, setVm] = useState('ssh://you@your-vm');
  const [shown, setShown] = useState(0);
  const [state, setState] = useState<'idle' | 'running' | 'done'>('idle');
  const timer = useRef<number | undefined>(undefined);
  const term = useRef<HTMLDivElement>(null);

  const sc = scenarios.find((s) => s.id === scenarioId)!;
  const value = sc.control ? values[sc.id] : '';
  const run: Run | undefined = runs[sc.runId(value)];
  const vmOk = sshHost.test(vm);
  const host = remote && vmOk ? vm : '';
  const code = useMemo(() => sc.snippet(value, host), [sc, value, host]);

  const stop = () => window.clearTimeout(timer.current);
  useEffect(() => {
    stop();
    setShown(0);
    setState('idle');
    return stop;
  }, [scenarioId, value]);
  useEffect(() => {
    if (term.current) term.current.scrollTop = term.current.scrollHeight;
  }, [shown]);

  const play = () => {
    if (!run) return;
    stop();
    setShown(0);
    if (reduced()) {
      setShown(run.events.length);
      setState('done');
      return;
    }
    setState('running');
    const step = (i: number) => {
      setShown(i);
      if (i >= run.events.length) return setState('done');
      const wait = i === 0 ? 350 : Math.min((run.events[i][0] - run.events[i - 1][0]) * 1000, cap);
      timer.current = window.setTimeout(() => step(i + 1), wait);
    };
    step(0);
  };

  const finished = state === 'done' && run;
  return (
    <section className="demo" id="demo" aria-labelledby="demo-title">
      <div className="wrap">
        <div className="demo-head">
          <span className="kicker">Demo</span>
          <h2 className="d" id="demo-title">Pick the limits, run the code</h2>
          <p className="lead">
            Choose where the sandbox runs and which limit to test, then run it. Each run below is a real one, recorded on gVisor with its original timing and replayed here. It is a recording, not a live machine.
          </p>
        </div>

        <div className="demo-grid">
          <div className="demo-panel">
            <fieldset className="demo-field">
              <legend>Where it runs</legend>
              <div className="demo-seg">
                {[['local', 'This machine'], ['remote', 'A remote VM']].map(([k, label]) => (
                  <span key={k}>
                    <input type="radio" name="demo-where" id={`demo-where-${k}`} checked={(k === 'remote') === remote} onChange={() => setRemote(k === 'remote')} data-testid={`demo-where-${k}`} />
                    <label htmlFor={`demo-where-${k}`}>{label}</label>
                  </span>
                ))}
              </div>
              {remote && (
                <div className="demo-vm">
                  <label htmlFor="demo-vm">Docker host</label>
                  <input id="demo-vm" type="text" value={vm} maxLength={80} spellCheck={false} autoComplete="off" onChange={(e) => setVm(e.target.value.trim())} aria-invalid={!vmOk} aria-describedby="demo-vm-note" data-testid="demo-vm" />
                  <p id="demo-vm-note" className={vmOk ? undefined : 'is-bad'}>
                    {vmOk ? 'Same sandbox, run on that machine: this only changes the code.' : 'Use ssh://user@host, e.g. ssh://ubuntu@10.0.0.5'}
                  </p>
                </div>
              )}
            </fieldset>

            <Radios name="demo-scenario" label="Limit to test" value={scenarioId} onChange={setScenarioId} options={scenarios.map((s) => ({ value: s.id, label: s.label }))} />
            {sc.control && <Radios name={`demo-${sc.id}`} label={sc.control.label} value={value} onChange={(v) => setValues({ ...values, [sc.id]: v })} options={sc.control.options} />}
            <p className="demo-ask">{sc.ask}</p>
          </div>

          <div className="demo-run">
            <Code code={code} file="python" />
            <div className="demo-term">
              <div className="demo-bar">
                <span>inside the sandbox</span>
                <button type="button" className="demo-play" onClick={play} disabled={!run || state === 'running'} data-testid="demo-run">
                  {state === 'idle' ? <Play size={14} aria-hidden="true" /> : <RotateCcw size={14} aria-hidden="true" />}
                  {state === 'idle' ? 'Run it' : state === 'running' ? 'Running' : 'Run again'}
                </button>
              </div>
              <div className="demo-out" ref={term} role="log" aria-live="polite" aria-label="Output of the recorded run" tabIndex={0}>
                {!run && <p className="demo-empty">No recording for this combination.</p>}
                {run && state === 'idle' && <p className="demo-empty">Press Run it to replay the recording.</p>}
                {run?.events.slice(0, shown).map(([t, text], i) => (
                  <div key={i} className={`demo-line ${tone(text) ?? ''}`} title={text.length > 120 ? text : undefined}>
                    <span className="demo-t">{t.toFixed(1)}s</span>
                    <span>{text}</span>
                  </div>
                ))}
              </div>
              {finished && <p className="demo-take" data-testid="demo-takeaway">{sc.takeaway(run)}</p>}
            </div>
            {finished && run.detail && (
              <details className="demo-script">
                <summary>The error as docker and runsc worded it</summary>
                <Code code={run.detail} file="exec() raised" />
              </details>
            )}
            {run?.script && (
              <details className="demo-script">
                <summary>The script it ran</summary>
                <Code code={run.script} file={sc.file} />
              </details>
            )}
          </div>
        </div>

        <p className="demo-prov">
          Recorded {meta.date ?? 'recently'} on a GitHub-hosted runner with {meta.runsc ?? 'gVisor'}, image <code>{meta.image}</code>, by{' '}
          <a href="https://github.com/cr-sbarbouche/agvisor/blob/main/site/demo/record.py" target="_blank" rel="noreferrer">site/demo/record.py</a>
          {meta.run && meta.repository && (
            <>
              {' '}(<a href={`https://github.com/${meta.repository}/actions/runs/${meta.run}`} target="_blank" rel="noreferrer">the CI run</a>)
            </>
          )}
          . Run the same thing yourself: <code>pip install agvisor</code>.
        </p>
      </div>
    </section>
  );
}
