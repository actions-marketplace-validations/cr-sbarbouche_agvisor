import { useEffect, useMemo, useRef, useState } from 'react';
import { Play, RotateCcw } from 'lucide-react';
import { Code } from './code';
import { mb, replay, simulate, type Box, type Config, type Workload } from './demo-sim';

type Option<T> = { value: T; label: string };

const machines = [2, 4, 8].map((cores) => ({ value: cores, label: `${cores} cores · ${cores * 4} GB` })); // 4 GB per core
const workloads: (Option<Workload> & { ask: string })[] = [
  { value: 'memory', label: 'Memory', ask: 'The first sandbox runs a script that holds more and more memory.' },
  { value: 'procs', label: 'Processes', ask: 'The first sandbox runs a script that starts processes without end.' },
  { value: 'cpu', label: 'CPU', ask: 'The first sandbox runs four busy loops that each want a whole core.' },
  { value: 'network', label: 'Network', ask: 'The first sandbox runs a script that makes three requests.' },
  { value: 'privileges', label: 'Privileges', ask: 'The first sandbox runs a script that, as root, tries to change an owner and switch user.' },
];
const stateLabel = { ready: 'Ready', running: 'Running', done: 'Done', capped: 'At its limit', ended: 'Ended' } as const;

const reduced = () => typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const sshHost = /^ssh:\/\/[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(:\d{1,5})?$/;
const gap = ',\n' + ' '.repeat(20); // lines arguments up under `create_sandbox(`

function snippet(c: Config, host: string) {
  const args = [
    '"python:3.12-slim"',
    host && `host="${host}"`,
    `limits=Limits(cpus=${c.cpus}, memory="${c.memMB >= 1024 ? c.memMB / 1024 + 'g' : c.memMB + 'm'}", pids=${c.pids})`,
    { none: 'network="none"', allowlist: 'egress=["pypi.org", "files.pythonhosted.org"]', open: 'egress=["*"]' }[c.network],
    c.hardened && 'hardened=True',
  ].filter(Boolean);
  const run = {
    memory: 'sb.exec("python3 hog.py")      # holds 128 MB more each step',
    procs: 'sb.exec("python3 spawn.py")    # starts a sleeping process, again and again',
    cpu: 'sb.spawn("sh burn.sh")          # four busy loops\n    print(sb.stats()["cpu"])      # percent of one core',
    network: `sb.exec("python3 fetch.py")\n    print(sb.${c.network === 'open' ? 'egress_seen' : 'egress_denied'}())`,
    privileges: 'sb.exec("python3 probe.py")   # chown and setuid',
  }[c.workload];
  const note = c.count > 1 ? `# sandbox-1 of ${c.count}; the others are made the same way\n` : '';
  return `from agvisor import create_sandbox, Limits\n\n${note}with create_sandbox(${args.join(gap)}) as sb:\n    ${run}`;
}

function Seg<T extends string | number | boolean>({ name, label, options, value, onChange }: { name: string; label: string; options: Option<T>[]; value: T; onChange: (v: T) => void }) {
  return (
    <fieldset className="demo-field">
      <legend>{label}</legend>
      <div className="demo-seg">
        {options.map((o) => (
          <span key={String(o.value)}>
            <input type="radio" name={name} id={`${name}-${o.value}`} checked={value === o.value} onChange={() => onChange(o.value)} data-testid={`${name}-${o.value}`} />
            <label htmlFor={`${name}-${o.value}`}>{o.label}</label>
          </span>
        ))}
      </div>
    </fieldset>
  );
}

function Meter({ label, owner, now, peak, max, text }: { label: string; owner?: string; now: number; peak?: number; max: number; text: string }) {
  const ratio = Math.min(1, now / max);
  const top = Math.min(1, (peak ?? 0) / max);
  return (
    <div className="demo-meter">
      <div>
        <span>{label}</span>
        <span>{text}</span>
      </div>
      <div className="demo-track" role="meter" aria-label={owner ? `${owner} ${label}` : label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={Math.round(now)} aria-valuetext={text}>
        <div className={ratio >= 0.9 ? 'demo-fill is-hot' : 'demo-fill'} style={{ width: `${ratio * 100}%` }} />
        {top > ratio && <div className="demo-peak" style={{ left: `calc(${top * 100}% - 2px)` }} title="highest it reached" />}
      </div>
    </div>
  );
}

function Tile({ i, box, c }: { i: number; box: Box; c: Config }) {
  const name = `sandbox-${i + 1}`;
  return (
    <div className="demo-box" data-testid={`demo-box-${i + 1}`}>
      <div className="demo-box-top">
        <strong>{name}</strong>
        <span className={`demo-state is-${box.state}`}>{stateLabel[box.state]}</span>
      </div>
      <Meter owner={name} label="CPU" now={box.meters.cpu} peak={box.peak.cpu} max={c.cpus * 100} text={`${Math.round(box.meters.cpu)}% of ${c.cpus * 100}%`} />
      <Meter owner={name} label="Memory" now={box.meters.mem} peak={box.peak.mem} max={c.memMB} text={`${Math.round(box.meters.mem)} MB of ${mb(c.memMB)}`} />
      <Meter owner={name} label="Processes" now={box.meters.pids} peak={box.peak.pids} max={c.pids} text={`${box.meters.pids} of ${c.pids}`} />
    </div>
  );
}

export function Demo() {
  const [cfg, setCfg] = useState<Config>({ vmCpus: 4, vmMemMB: 16384, count: 3, cpus: 2, memMB: 512, pids: 256, network: 'allowlist', hardened: false, workload: 'memory' });
  const [remote, setRemote] = useState(false);
  const [vm, setVm] = useState('ssh://you@your-vm');
  const [shown, setShown] = useState(0);
  const [state, setState] = useState<'idle' | 'running' | 'done'>('idle');
  const timer = useRef<number | undefined>(undefined);
  const log = useRef<HTMLDivElement>(null);
  const set = <K extends keyof Config>(k: K, v: Config[K]) => setCfg((c) => ({ ...c, [k]: v }));

  const sim = useMemo(() => simulate(cfg), [cfg]);
  const boxes = replay(sim.steps, cfg.count, shown);
  const vmOk = sshHost.test(vm);
  const host = remote && vmOk ? vm : '';
  const code = useMemo(() => snippet(cfg, host), [cfg, host]);
  const used = boxes.reduce((a, b) => ({ cpu: a.cpu + b.meters.cpu, mem: a.mem + b.meters.mem }), { cpu: 0, mem: 0 });
  const overCpu = cfg.count * cfg.cpus > cfg.vmCpus;
  const overMem = cfg.count * cfg.memMB > cfg.vmMemMB;

  const stop = () => window.clearTimeout(timer.current);
  useEffect(() => {
    stop();
    setShown(0);
    setState('idle');
    return stop;
  }, [cfg]);
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [shown]);

  const play = () => {
    stop();
    setShown(0);
    const n = sim.steps.length;
    if (reduced()) {
      setShown(n);
      return setState('done');
    }
    setState('running');
    const next = (i: number) => {
      setShown(i);
      if (i >= n) return setState('done');
      timer.current = window.setTimeout(() => next(i + 1), i === 0 ? 300 : Math.min(sim.steps[i].at - sim.steps[i - 1].at, 700));
    };
    next(0);
  };

  return (
    <section className="demo" id="demo" aria-labelledby="demo-title">
      <div className="wrap">
        <div className="demo-head">
          <span className="kicker">Demo</span>
          <h2 className="d" id="demo-title">Set up a machine, then test the limits</h2>
          <p className="lead">
            Choose a machine, how many sandboxes it hosts and the limits each one gets, then pick what the first sandbox runs. <strong>This is a simulation that runs in your browser</strong>: it models how the limits behave, and nothing runs on a real machine.
          </p>
        </div>

        <div className="demo-grid">
          <div className="demo-panel">
            <div className="demo-group">
              <h3>Machine</h3>
              <Seg<boolean> name="demo-where" label="Where it runs" value={remote} onChange={setRemote} options={[{ value: false, label: 'This machine' }, { value: true, label: 'A remote VM' }]} />
              {remote && (
                <div className="demo-ssh">
                  <label htmlFor="demo-vm">Docker host</label>
                  <input id="demo-vm" type="text" value={vm} maxLength={80} spellCheck={false} autoComplete="off" onChange={(e) => setVm(e.target.value.trim())} aria-invalid={!vmOk} aria-describedby="demo-vm-note" data-testid="demo-vm" />
                  <p id="demo-vm-note" className={vmOk ? undefined : 'is-bad'}>{vmOk ? 'Used as host= in the code below.' : 'Use ssh://user@host, e.g. ssh://ubuntu@10.0.0.5'}</p>
                </div>
              )}
              <Seg name="demo-size" label="Size" value={cfg.vmCpus} onChange={(v) => setCfg((c) => ({ ...c, vmCpus: v, vmMemMB: v * 4096 }))} options={machines} />
              <Seg name="demo-count" label="Sandboxes" value={cfg.count} onChange={(v) => set('count', v)} options={[1, 2, 3, 4].map((n) => ({ value: n, label: String(n) }))} />
            </div>

            <div className="demo-group">
              <h3>Limits for each sandbox</h3>
              <Seg name="demo-cpus" label="CPU" value={cfg.cpus} onChange={(v) => set('cpus', v)} options={[1, 2, 4].map((n) => ({ value: n, label: n === 1 ? '1 core' : `${n} cores` }))} />
              <Seg name="demo-mem" label="Memory" value={cfg.memMB} onChange={(v) => set('memMB', v)} options={[256, 512, 1024, 2048].map((n) => ({ value: n, label: mb(n) }))} />
              <Seg name="demo-pids" label="Processes" value={cfg.pids} onChange={(v) => set('pids', v)} options={[64, 256, 512].map((n) => ({ value: n, label: String(n) }))} />
              <Seg name="demo-net" label="Network" value={cfg.network} onChange={(v) => set('network', v)} options={[{ value: 'none', label: 'Off' }, { value: 'allowlist', label: 'Allowlist' }, { value: 'open', label: 'Open, logged' }]} />
              <Seg name="demo-hard" label="Capabilities" value={cfg.hardened} onChange={(v) => set('hardened', v)} options={[{ value: false, label: 'Default' }, { value: true, label: 'hardened=True' }]} />
            </div>

            <div className="demo-group">
              <h3>What runs</h3>
              <Seg name="demo-work" label="First sandbox" value={cfg.workload} onChange={(v) => set('workload', v)} options={workloads} />
              <p className="demo-ask">{workloads.find((w) => w.value === cfg.workload)!.ask}</p>
            </div>
          </div>

          <div className="demo-stage">
            <div className="demo-toolbar">
              <span className="demo-status" aria-live="polite">{state === 'idle' ? 'Simulation: ready' : state === 'running' ? 'Simulation: running' : 'Simulation: finished'}</span>
              <button type="button" className="demo-play" onClick={play} disabled={state === 'running' || (remote && !vmOk)} data-testid="demo-run">
                {state === 'idle' ? <Play size={14} aria-hidden="true" /> : <RotateCcw size={14} aria-hidden="true" />}
                {state === 'idle' ? 'Run simulation' : state === 'running' ? 'Running' : 'Run again'}
              </button>
            </div>

            <div className="demo-host" data-testid="demo-host">
              <div className="demo-host-top">
                <strong title={host || undefined}>{host ? host.replace(/^ssh:\/\//, '') : 'This machine'}</strong>
                <span>{cfg.vmCpus} cores · {mb(cfg.vmMemMB)}</span>
              </div>
              <div className="demo-host-bars">
                <Meter owner="Machine" label="CPU in use" now={used.cpu} max={cfg.vmCpus * 100} text={`${(used.cpu / 100).toFixed(1)} of ${cfg.vmCpus} cores`} />
                <Meter owner="Machine" label="Memory in use" now={used.mem} max={cfg.vmMemMB} text={`${(used.mem / 1024).toFixed(1)} of ${cfg.vmMemMB / 1024} GB`} />
              </div>
              {(overCpu || overMem) && (
                <p className="demo-note">
                  The limits add up to {[overCpu && `${cfg.count * cfg.cpus} cores`, overMem && mb(cfg.count * cfg.memMB)].filter(Boolean).join(' and ')} on a machine with {[overCpu && `${cfg.vmCpus} cores`, overMem && mb(cfg.vmMemMB)].filter(Boolean).join(' and ')}. Limits are ceilings, not reservations: sandboxes that are all busy at once would share what is there.
                </p>
              )}
            </div>

            <div className="demo-boxes">
              {boxes.map((b, i) => <Tile key={i} i={i} box={b} c={cfg} />)}
            </div>
            {state === 'done' && <p className="demo-legend">The tick on a bar marks the highest it reached.</p>}

            <div className="demo-term">
              <div className="demo-bar">simulated events</div>
              <div className="demo-out" ref={log} role="log" aria-label="Simulated events" tabIndex={0}>
                {shown === 0 && <p className="demo-empty">Press Run simulation.</p>}
                {sim.steps.slice(0, shown).map((s, i) => (
                  <div key={i} className={`demo-line is-${s.tone}`}>
                    <span className="demo-t">{(s.at / 1000).toFixed(1)}s</span>
                    <span className="demo-tag">sandbox-{s.box + 1}</span>
                    <span>{s.text}</span>
                  </div>
                ))}
              </div>
              {state === 'done' && <p className="demo-take" data-testid="demo-takeaway">{sim.verdict}</p>}
            </div>

            <div className="demo-code">
              <h3>The same setup in code</h3>
              <Code code={code} file="python" />
              <p className="demo-prov">The numbers above are modelled, not measured. To try the real thing: <code>pip install agvisor</code>.</p>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
