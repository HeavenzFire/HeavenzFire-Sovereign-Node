'use strict';

// Reproducible, non-executing scale benchmark for the CDEF CommonJS reference
// scheduler. Measures planning only; it does not launch workers or perform work.
const { performance } = require('node:perf_hooks');
const { DeterministicScheduler, topoSort } = require('../runtime/unified_hub/cdef-scheduler.cjs');
const { WorkerRegistry } = require('../runtime/unified_hub/cdef-worker-registry.cjs');
const { Guardian } = require('../runtime/unified_hub/cdef-guardian.cjs');

const SIZES = (process.env.CDEF_BENCH_SIZES || '100,500,1000')
  .split(',').map(Number);
const REPEATS = Number(process.env.CDEF_BENCH_REPEATS || 5);
const CAPACITY = 64;

function fixture(taskCount) {
  let now = 1_000_000;
  const clock = () => now;
  const registry = new WorkerRegistry({ clock });
  const workerCount = Math.ceil(taskCount / CAPACITY);
  for (let i = 0; i < workerCount; i++) {
    registry.register('worker-' + String(i).padStart(5, '0'),
      ['bell-ghz'], ['quantum'], { max_concurrency: CAPACITY });
  }
  const tasks = Array.from({ length: taskCount }, (_, i) => ({
    task_id: 'task-' + String(i).padStart(6, '0'),
    domain: 'quantum',
    operation: 'bell-ghz',
    inputs: { ordinal: i },
    dependencies: []
  }));
  return {
    clock,
    registry,
    guardian: new Guardian({ clock }),
    plan: { plan_id: 'scale-' + taskCount, tasks }
  };
}

function percentile(values, p) {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.ceil(p * sorted.length) - 1)];
}

function run(taskCount) {
  const elapsedMs = [];
  let last = null;
  for (let iteration = 0; iteration < REPEATS + 1; iteration++) {
    const f = fixture(taskCount);
    const scheduler = new DeterministicScheduler({ clock: f.clock });
    const start = performance.now();
    const result = scheduler.schedule(f.plan, f.registry, f.guardian);
    const duration = performance.now() - start;
    if (iteration > 0) elapsedMs.push(duration); // first pass is warm-up
    last = result;
  }

  const assigned = last.assignments.filter(x => x.state === 'READY');
  const counts = new Map();
  for (const item of assigned) counts.set(item.worker_id, (counts.get(item.worker_id) || 0) + 1);
  const maxObservedWorkerLoad = Math.max(0, ...counts.values());
  const expectedWorkers = Math.ceil(taskCount / CAPACITY);
  const checks = {
    allTasksAccountedFor: last.assignments.length === taskCount,
    allTasksAssigned: assigned.length === taskCount,
    workerCapacityRespected: maxObservedWorkerLoad <= CAPACITY,
    expectedWorkerPoolUsed: counts.size === expectedWorkers,
    stableTaskOrder: last.assignments.every((x, i) => x.task_id === 'task-' + String(i).padStart(6, '0'))
  };
  if (Object.values(checks).some(value => !value)) {
    throw new Error('Benchmark invariant failed: ' + JSON.stringify(checks));
  }
  const medianMs = percentile(elapsedMs, 0.5);
  return {
    tasks: taskCount,
    workers: expectedWorkers,
    repeats: REPEATS,
    medianPlanningMs: Number(medianMs.toFixed(3)),
    p95PlanningMs: Number(percentile(elapsedMs, 0.95).toFixed(3)),
    medianTasksPerSecond: Math.round(taskCount / (medianMs / 1000)),
    maxObservedWorkerLoad,
    checks
  };
}

if (!Number.isInteger(REPEATS) || REPEATS < 2 || REPEATS > 30) {
  throw new Error('CDEF_BENCH_REPEATS must be an integer from 2 to 30');
}
if (!SIZES.length || SIZES.some(n => !Number.isInteger(n) || n < 1 || n > 10000)) {
  throw new Error('CDEF_BENCH_SIZES must contain integers from 1 to 10000');
}

// Keep the DAG primitive in the benchmark contract too: deterministic ordering
// is a prerequisite to scheduler scale measurements.
const dag = [{ task_id: 'a', dependencies: [] }, { task_id: 'b', dependencies: ['a'] }];
if (topoSort(dag).join(',') !== 'a,b') throw new Error('DAG ordering invariant failed');

const results = SIZES.map(run);
process.stdout.write(JSON.stringify({
  benchmark: 'cdef-scheduler-planning',
  version: 1,
  scope: 'in-process planning only; no worker dispatch or task execution',
  runtime: process.version,
  platform: process.platform,
  arch: process.arch,
  results
}, null, 2) + '\n');
