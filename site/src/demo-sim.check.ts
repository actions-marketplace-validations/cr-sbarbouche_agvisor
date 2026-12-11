// Run: node --experimental-strip-types site/src/demo-sim.check.ts
// Sweeps every combination of settings the demo offers and checks the timeline is sane, then pins the rules that matter.
import assert from 'node:assert/strict';
import { replay, simulate, type Config, type Network, type Workload } from './demo-sim.ts';

const workloads: Workload[] = ['memory', 'procs', 'cpu', 'network', 'privileges'];
const networks: Network[] = ['none', 'allowlist', 'open'];
let runs = 0;

for (const [vmCpus, vmMemMB] of [[2, 8192], [4, 16384], [8, 32768]])
  for (const count of [1, 2, 3, 4])
    for (const cpus of [1, 2, 4])
      for (const memMB of [256, 512, 1024, 2048])
        for (const pids of [64, 256, 512])
          for (const network of networks)
            for (const hardened of [false, true])
              for (const workload of workloads) {
                const c: Config = { vmCpus, vmMemMB, count, cpus, memMB, pids, network, hardened, workload };
                const { steps, verdict } = simulate(c);
                const tag = JSON.stringify(c);
                runs++;
                assert.ok(verdict.length > 20, tag);
                assert.ok(steps.length >= count + 2, tag);
                steps.forEach((s, i) => {
                  assert.ok(Number.isFinite(s.at) && s.at >= 0 && s.box >= 0 && s.box < count && s.text.length > 0, `${tag} step ${i}`);
                  if (i) assert.ok(s.at >= steps[i - 1].at, `${tag}: steps out of order at ${i}`);
                  assert.ok(!/NaN|undefined/.test(s.text), `${tag}: ${s.text}`);
                  // a meter never shows more than the limit it is drawn against
                  for (let u = 0; u <= i + 1; u++)
                    for (const b of replay(steps, count, u)) {
                      assert.ok(b.peak.mem >= b.meters.mem && b.peak.cpu >= b.meters.cpu && b.peak.pids >= b.meters.pids, `${tag}: peak below current`);
                      assert.ok(b.meters.mem >= 0 && b.meters.mem <= memMB, `${tag}: mem ${b.meters.mem}`);
                      assert.ok(b.meters.pids >= 0 && b.meters.pids <= pids, `${tag}: pids ${b.meters.pids}`);
                      assert.ok(b.meters.cpu >= 0 && b.meters.cpu <= Math.max(cpus, 1) * 100, `${tag}: cpu ${b.meters.cpu}`);
                    }
                });
                const end = replay(steps, count, steps.length);
                assert.ok(['done', 'capped', 'ended'].includes(end[0].state), `${tag}: first sandbox ends as ${end[0].state}`);
                end.slice(1).forEach((b) => assert.equal(b.state, 'done', `${tag}: other sandbox`));
                assert.ok(end.every((b) => b.meters.cpu <= 400), tag);
              }

const base: Config = { vmCpus: 4, vmMemMB: 16384, count: 3, cpus: 2, memMB: 512, pids: 256, network: 'allowlist', hardened: false, workload: 'memory' };
const ends = (c: Partial<Config>) => replay(simulate({ ...base, ...c }).steps, base.count, 1e9);

// memory: the limit ends the sandbox, a bigger one lets the script finish
assert.equal(ends({ memMB: 512 })[0].state, 'ended');
assert.equal(ends({ memMB: 2048 })[0].state, 'done');
assert.match(simulate({ ...base, memMB: 256 }).verdict, /holding 228 MB/);
assert.equal(ends({ memMB: 512 })[0].peak.mem, 484); // the tile still shows how far it got after the sandbox is gone
// processes: refused past the limit, but the sandbox stays up
assert.equal(ends({ workload: 'procs' })[0].state, 'capped');
// cpu: held to the limit, and to the machine
assert.equal(ends({ workload: 'cpu', cpus: 1 })[0].state, 'capped');
assert.equal(ends({ workload: 'cpu', cpus: 4, vmCpus: 8 })[0].state, 'done');
assert.match(simulate({ ...base, workload: 'cpu', cpus: 4, vmCpus: 2 }).verdict, /got 200%/);
// network: off refuses everything, open lets public hosts through but never the metadata address
const net = (network: Network) => simulate({ ...base, workload: 'network', network }).steps.filter((s) => s.text.startsWith('GET'));
assert.deepEqual(net('none').map((s) => s.tone), ['bad', 'bad', 'bad']);
assert.deepEqual(net('allowlist').map((s) => s.tone), ['ok', 'bad', 'bad']);
assert.deepEqual(net('open').map((s) => s.tone), ['ok', 'ok', 'bad']);
// privileges: hardened refuses both
const priv = (hardened: boolean) => simulate({ ...base, workload: 'privileges', hardened }).steps.filter((s) => /^(chown|setuid)/.test(s.text)).map((s) => s.tone);
assert.deepEqual(priv(false), ['ok', 'ok']);
assert.deepEqual(priv(true), ['bad', 'bad']);

console.log(`ok (${runs} configurations)`);
