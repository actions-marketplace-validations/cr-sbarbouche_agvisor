// A model of how agvisor's limits behave. Nothing here starts a sandbox or measures anything: it turns a configuration into a
// timeline of events, and the demo page plays that timeline back. The rules follow how the limits work in agvisor (a memory
// limit ends the sandbox, a process limit only refuses the next process, the CPU limit holds usage to the cores you set), but
// the numbers are illustrative.

export type Workload = 'memory' | 'procs' | 'cpu' | 'network' | 'privileges';
export type Network = 'none' | 'allowlist' | 'open';

export type Config = {
  vmCpus: number;
  vmMemMB: number;
  count: number; // sandboxes on the machine; the first runs the workload, the others a light job
  cpus: number; // limits, per sandbox
  memMB: number;
  pids: number;
  network: Network;
  hardened: boolean;
  workload: Workload;
};

export type Meters = { cpu: number; mem: number; pids: number }; // cpu: percent of one core, mem: MB
export type BoxState = 'ready' | 'running' | 'done' | 'capped' | 'ended';
export type Tone = 'info' | 'ok' | 'bad';
export type Step = { at: number; box: number; text: string; tone: Tone; set?: Partial<Meters>; state?: BoxState };
export type Box = { state: BoxState; meters: Meters; peak: Meters }; // peak: the highest each meter got

const ZERO: Meters = { cpu: 0, mem: 0, pids: 0 };
const LIGHT: Meters = { cpu: 5, mem: 60, pids: 4 };
const OVERHEAD = 100; // MB the interpreter holds before the script allocates anything
const CHUNK = 128; // MB the memory script adds per step
const WANT = 12; // steps it would take to finish: 100 + 12 * 128 = 1636 MB
const OWN = 16; // process slots the sandbox's own runtime uses

export const mb = (n: number) => (n >= 1024 ? `${n / 1024} GB` : `${n} MB`);

export function simulate(c: Config): { steps: Step[]; verdict: string } {
  const steps: Step[] = [];
  const add = (at: number, box: number, text: string, tone: Tone = 'info', set?: Partial<Meters>, state?: BoxState) => steps.push({ at, box, text, tone, set, state });
  for (let i = 0; i < c.count; i++) add(120 * i, i, `sandbox-${i + 1} started`, 'info', LIGHT, 'running');

  const t0 = 120 * c.count + 300;
  const w = (dt: number, text: string, tone: Tone = 'info', set?: Partial<Meters>, state?: BoxState) => add(t0 + dt, 0, text, tone, set, state);
  let verdict = '';

  if (c.workload === 'memory') {
    const fit = Math.max(0, Math.floor((c.memMB - OVERHEAD) / CHUNK)); // allocations that fit under the limit
    const n = Math.min(fit, WANT);
    w(0, `hog.py: interpreter up, holding ${OVERHEAD} MB`, 'info', { mem: OVERHEAD, cpu: 35, pids: 6 });
    for (let k = 1; k <= n; k++) w(k * 450, `holding ${OVERHEAD + k * CHUNK} MB`, 'info', { mem: OVERHEAD + k * CHUNK });
    const at = (n + 1) * 450;
    if (fit >= WANT) {
      w(at, `holding ${OVERHEAD + WANT * CHUNK} MB: finished`, 'ok', { cpu: 5 }, 'done');
      verdict = `The script peaked at ${OVERHEAD + WANT * CHUNK} MB, under the ${mb(c.memMB)} limit, so it finished. Lower the memory limit to see it stopped.`;
    } else {
      w(at, `the next ${CHUNK} MB would pass the ${mb(c.memMB)} limit`, 'bad');
      w(at + 300, 'sandbox-1 ended: exec() raised SandboxGone', 'bad', ZERO, 'ended');
      verdict = `sandbox-1 was ended at its ${mb(c.memMB)} limit after holding ${OVERHEAD + n * CHUNK} MB. The memory limit ends the whole sandbox; the machine and the other sandboxes carried on.`;
    }
  } else if (c.workload === 'procs') {
    const free = Math.max(0, c.pids - OWN);
    w(0, 'spawn.py: starting sleep processes', 'info', { pids: OWN, cpu: 20, mem: 80 });
    for (let k = 1; k <= 5; k++) w(k * 400, `${Math.round((free * k) / 5)} processes running`, 'info', { pids: OWN + Math.round((free * k) / 5) });
    w(2400, `process ${free + 1}: cannot allocate memory (process limit ${c.pids})`, 'bad', { cpu: 5 }, 'capped');
    w(2700, 'sandbox-1 is still up: exec() returned', 'ok');
    verdict = `The limit refused process ${free + 1} and sandbox-1 stayed up. The sandbox's own threads count toward the limit, so fewer of yours fit than the number says. Nothing else noticed.`;
  } else if (c.workload === 'cpu') {
    const eff = Math.min(c.cpus, c.vmCpus, 4); // cores the four loops can actually get
    w(0, 'burn.sh: 4 busy loops, each wants a whole core', 'info', { cpu: 100, mem: 70, pids: 8 });
    w(600, `using ${eff * 50}% so far`, 'info', { cpu: eff * 50 });
    w(1200, `using ${eff * 100}% (the loops want 400%)${eff < c.cpus ? `; the machine has ${c.vmCpus} cores` : ''}`, 'info', { cpu: eff * 100 });
    w(1900, 'loops stopped', 'ok', { cpu: 5 }, eff < 4 ? 'capped' : 'done');
    verdict =
      eff < 4
        ? `Four loops wanted 400% and sandbox-1 got ${eff * 100}%. The limit holds a busy sandbox to its share, so the others keep theirs.`
        : `The limit (${c.cpus} cores) is as much as the four loops want, so nothing was held back.`;
  } else if (c.workload === 'network') {
    const metadata = (h: string) => h.startsWith('169.'); // the cloud metadata address is never reachable
    const allowed = (h: string) => (c.network === 'open' ? !metadata(h) : c.network === 'allowlist' && h === 'pypi.org');
    w(0, 'fetch.py: three requests', 'info', { cpu: 15, mem: 90, pids: 6 });
    ['pypi.org', 'api.example.com', '169.254.169.254'].forEach((h, i) => {
      const why = c.network === 'none' ? 'no network (network="none")' : metadata(h) ? 'refused: the cloud metadata address is never allowed' : 'refused by the egress proxy: not on the allowlist';
      w(500 * (i + 1), `GET ${h}: ${allowed(h) ? '200 ok' : why}`, allowed(h) ? 'ok' : 'bad');
    });
    if (c.network === 'allowlist') w(2000, 'egress_denied(): api.example.com:443, 169.254.169.254:80', 'info');
    if (c.network === 'open') w(2000, 'egress_seen(): pypi.org:443, api.example.com:443', 'info');
    w(2300, 'fetch.py finished', 'info', { cpu: 5 }, 'done');
    verdict = {
      none: 'With the network off nothing resolves and nothing connects.',
      allowlist: 'Only the listed host got through. egress_denied() shows what else the code asked for, so you can decide whether to allow it.',
      open: 'Every public host got through and was logged; egress_seen() is the allowlist for this code. The metadata address stayed refused.',
    }[c.network];
  } else {
    w(0, 'probe.py: root inside tries chown and setuid', 'info', { cpu: 10, mem: 65, pids: 5 });
    if (c.hardened) {
      w(500, 'chown: operation not permitted', 'bad');
      w(1000, 'setuid: operation not permitted', 'bad');
      w(1400, 'capabilities held: none, no_new_privs set', 'info', { cpu: 5 }, 'done');
      verdict = 'No capability left and no way to gain one: both calls were refused. gVisor was already underneath; hardened=True is a second layer.';
    } else {
      w(500, 'chown: ok', 'ok');
      w(1000, 'setuid: ok', 'ok');
      w(1400, 'capabilities held: the usual root set', 'info', { cpu: 5 }, 'done');
      verdict = 'Root inside the sandbox can still change an owner and switch user. Turn on hardened=True to take that away.';
    }
  }

  const end = Math.max(...steps.map((s) => s.at));
  for (let i = 1; i < c.count; i++) add(end + 250 + 120 * (i - 1), i, 'light job finished, not affected', 'ok', ZERO, 'done');
  steps.sort((a, b) => a.at - b.at); // stable, so equal times keep the order they were added in
  return { steps, verdict };
}

// What every sandbox looks like after the first `upto` steps.
export function replay(steps: Step[], count: number, upto: number): Box[] {
  const boxes: Box[] = Array.from({ length: count }, () => ({ state: 'ready', meters: { ...ZERO }, peak: { ...ZERO } }));
  for (const s of steps.slice(0, upto)) {
    const b = boxes[s.box];
    if (s.set) {
      b.meters = { ...b.meters, ...s.set };
      b.peak = { cpu: Math.max(b.peak.cpu, b.meters.cpu), mem: Math.max(b.peak.mem, b.meters.mem), pids: Math.max(b.peak.pids, b.meters.pids) };
    }
    if (s.state) b.state = s.state;
  }
  return boxes;
}
