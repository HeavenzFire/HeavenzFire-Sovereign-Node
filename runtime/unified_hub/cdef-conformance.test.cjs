'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {WorkerRegistry,WorkerRegistryError}=require('./cdef-worker-registry.cjs');
const {Guardian}=require('./cdef-guardian.cjs');
const {topoSort,SchedulerError,DeterministicScheduler}=require('./cdef-scheduler.cjs');
const fixture=JSON.parse(fs.readFileSync(path.join(__dirname,'cdef-conformance-v1.json'),'utf8'));
const clock=()=>fixture.clock.registered_at;
const registry=new WorkerRegistry({clock});
for(const worker of fixture.workers){
  registry.register(worker.worker_id,worker.operations,worker.domains,{max_concurrency:worker.max_concurrency});
}
let checks=0;
for(const test of fixture.worker_capacity_cases){
  const local=new WorkerRegistry({clock});
  if(test.expected_valid){
    const worker=local.register(test.worker_id,['bell-ghz'],['quantum'],test.input);
    assert.equal(worker.max_concurrency,test.expected,'worker capacity '+test.name);
    assert.equal(local.get(test.worker_id).max_concurrency,test.expected,'persisted in-memory capacity '+test.name);
  } else {
    assert.throws(()=>local.register(test.worker_id,['bell-ghz'],['quantum'],test.input),
      error=>error instanceof WorkerRegistryError&&error.code===test.error,'worker capacity rejection '+test.name);
  }
  checks++;
}
for(const test of fixture.capacity_scheduling_cases){
  const localRegistry=new WorkerRegistry({clock});
  localRegistry.register(test.worker.worker_id,[test.worker.operation],[test.worker.domain],{max_concurrency:test.worker.max_concurrency});
  const scheduler=new DeterministicScheduler({clock});
  const plan={plan_id:'capacity-'+test.name,tasks:test.tasks.map(task_id=>({
    task_id,domain:test.worker.domain,operation:test.worker.operation,inputs:{},dependencies:[]
  }))};
  const result=scheduler.schedule(plan,localRegistry,new Guardian({clock}));
  const assigned=result.assignments.filter(item=>item.worker_id===test.worker.worker_id);
  const unassigned=result.assignments.filter(item=>item.worker_id===null);
  assert.equal(assigned.length,test.expected_assigned_count,'capacity assigned count '+test.name);
  assert.equal(unassigned.length,test.expected_unassigned_count,'capacity unassigned count '+test.name);
  checks++;
}
for(const test of fixture.capability_queries){
  const actual=registry.findCapable(test.domain,test.operation,test.required).map(w=>w.worker_id);
  assert.deepEqual(actual,test.expected,'capability query '+JSON.stringify(test));
  checks++;
}
for(const test of fixture.liveness){
  const local=new WorkerRegistry({clock});
  local.register('heartbeat-worker',['bell-ghz'],['quantum']);
  const counts=local.sweep(fixture.clock.registered_at+test.age_seconds);
  const actual=counts.OFFLINE===1?'OFFLINE':counts.SUSPECT===1?'SUSPECT':'ONLINE';
  assert.equal(actual,test.expected,'liveness age '+test.age_seconds);
  checks++;
}
for(const test of fixture.dag_cases){
  if(test.expected_error){
    assert.throws(()=>topoSort(test.tasks),error=>error.code===test.expected_error,'DAG error '+test.name);
  } else {
    assert.deepEqual(topoSort(test.tasks),test.expected_order,'DAG order '+test.name);
  }
  checks++;
}
const guardian=new Guardian({clock});
for(const test of fixture.guardian_cases){
  const worker={worker_id:'fixture-worker',state:test.worker_state};
  const actual=guardian.evaluate('shared-fixture',test.task,worker);
  assert.equal(actual.allowed,test.expected_allowed,'Guardian allowed: '+test.name);
  assert.equal(actual.reason,test.expected_reason,'Guardian reason: '+test.name);
  checks++;
}
process.stdout.write('CDEF cross-runtime conformance: '+checks+' shared vectors PASS\n');
