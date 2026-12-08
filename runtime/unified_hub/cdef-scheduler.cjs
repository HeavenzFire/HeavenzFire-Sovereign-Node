'use strict';
const crypto=require('node:crypto');
const {ALLOWED_OPERATIONS}=require('./cdef-guardian.cjs');
const LEASE_MS=90_000;
const VALID_PROVENANCE=new Set(['emulated','simulated','analytical','measured']);
class SchedulerError extends Error { constructor(code,message){super(message);this.name='SchedulerError';this.code=code;} }
function topoSort(tasks) {
  if(!Array.isArray(tasks))throw new SchedulerError('INVALID_PLAN','tasks must be an array');
  const byId=new Map();
  for(const t of tasks){
    if(!t||typeof t!=='object'||typeof t.task_id!=='string'||!t.task_id.trim())throw new SchedulerError('INVALID_CONTRACT','every task requires task_id');
    if(byId.has(t.task_id))throw new SchedulerError('DUPLICATE_TASK','duplicate task_id: '+t.task_id);
    if(!Array.isArray(t.dependencies||[]))throw new SchedulerError('INVALID_DEPENDENCIES','dependencies must be an array');
    byId.set(t.task_id,t);
  }
  const degree=new Map([...byId.keys()].map(id=>[id,0])),children=new Map([...byId.keys()].map(id=>[id,[]]));
  for(const t of tasks)for(const dep of t.dependencies||[]){
    if(!byId.has(dep))throw new SchedulerError('UNKNOWN_DEPENDENCY','unknown dependency: '+dep);
    if(dep===t.task_id)throw new SchedulerError('DAG_CYCLE','task cannot depend on itself: '+dep);
    degree.set(t.task_id,degree.get(t.task_id)+1);children.get(dep).push(t.task_id);
  }
  const ready=[...degree].filter(([,n])=>n===0).map(([id])=>id).sort(),ordered=[];
  while(ready.length){const id=ready.shift();ordered.push(id);for(const child of children.get(id).sort()){degree.set(child,degree.get(child)-1);if(degree.get(child)===0){ready.push(child);ready.sort();}}}
  if(ordered.length!==tasks.length)throw new SchedulerError('DAG_CYCLE','dependency cycle: '+[...degree].filter(([,n])=>n>0).map(([id])=>id).sort().join(','));
  return ordered;
}
class DeterministicScheduler {
  constructor(options={}){this.clock=typeof options.clock==='function'?options.clock:Date.now;this.leaseMs=Number.isInteger(options.leaseMs)&&options.leaseMs>0?options.leaseMs:LEASE_MS;this.maxAttempts=Number.isInteger(options.maxAttempts)&&options.maxAttempts>0?options.maxAttempts:3;this.tasks=new Map();this.planTasks=new Map();}
  _expire(timestamp){
    for(const r of this.tasks.values())if(r.state==='READY'&&r.lease&&r.lease.expires_at<=timestamp){r.state=r.attempt>=this.maxAttempts?'FAILED':'PENDING';r.reason=r.state==='FAILED'?'LEASE_EXPIRED_MAX_ATTEMPTS':'LEASE_EXPIRED';r.worker_id=null;r.lease=null;}
  }
  sweep(registry,timestamp=this.clock()){
    const live=registry.sweep(timestamp),offline=new Set(live.offlineWorkers),released=[];
    for(const r of this.tasks.values())if(r.state==='READY'&&r.worker_id&&offline.has(r.worker_id)){released.push(r.task_id);r.state='PENDING';r.reason='WORKER_OFFLINE';r.worker_id=null;r.lease=null;}
    this._expire(timestamp);return {...live,leases_released:released.sort()};
  }
  schedule(plan,registry,guardian,options={}){
    const timestamp=Number.isFinite(options.timestamp)?options.timestamp:this.clock();
    const planId=plan&&(plan.plan_id||plan.run_id);
    if(!plan||typeof plan!=='object'||Array.isArray(plan)||typeof planId!=='string'||!planId.trim())throw new SchedulerError('INVALID_PLAN','plan_id or run_id is required');
    const tasks=Array.isArray(plan.tasks)?plan.tasks:null;if(!tasks)throw new SchedulerError('INVALID_PLAN','tasks must be an array');
    const order=topoSort(tasks),byId=new Map(tasks.map(t=>[t.task_id,t]));this.sweep(registry,timestamp);
    const states=new Map(),assignments=[];\n    const activeByWorker=new Map();\n    for(const record of this.tasks.values())if(record.state==='READY'&&record.lease&&record.lease.expires_at>timestamp&&record.worker_id)activeByWorker.set(record.worker_id,(activeByWorker.get(record.worker_id)||0)+1);
    for(const id of order){
      const task=byId.get(id),deps=task.dependencies||[],prior=this.tasks.get(id);
      if(prior&&prior.plan_id!==planId)throw new SchedulerError('TASK_ID_CONFLICT','task_id already belongs to another plan: '+id);
      if(prior&&['CANCELLED','COMPLETED','BLOCKED','FAILED'].includes(prior.state)){states.set(id,prior.state);assignments.push(this._snapshot(prior));continue;}
      if(!task||typeof task.domain!=='string'||!task.domain.trim()||typeof task.operation!=='string'||!task.operation.trim()){
        const decision=guardian&&typeof guardian.evaluate==='function'?guardian.evaluate(planId,task,null):null;
        const r=this._upsert(id,planId,{state:'BLOCKED',reason:decision?decision.reason:'INVALID_CONTRACT',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;
      }
      if(deps.some(dep=>['BLOCKED','CANCELLED','FAILED'].includes(states.get(dep)))){
        const r=this._upsert(id,planId,{state:'BLOCKED',reason:'UPSTREAM_BLOCKED',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;
      }
      if(deps.some(dep=>states.get(dep)!=='COMPLETED')){
        const r=this._upsert(id,planId,{state:'PENDING',reason:'DEPENDENCIES_PENDING',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;
      }
      if(!ALLOWED_OPERATIONS.has(task.operation)){
        const decision=guardian&&typeof guardian.evaluate==='function'?guardian.evaluate(planId,task,null):null;
        const r=this._upsert(id,planId,{state:'BLOCKED',reason:decision?decision.reason:'OPERATION_NOT_ALLOWLISTED',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;
      }
      if(!guardian||typeof guardian.evaluate!=='function'){
        const r=this._upsert(id,planId,{state:'BLOCKED',reason:'GUARDIAN_REQUIRED',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;
      }
      const existing=this.tasks.get(id);
      if(existing&&existing.state==='READY'&&existing.lease&&existing.lease.expires_at>timestamp){states.set(id,existing.state);assignments.push(this._snapshot(existing));continue;}
      const candidates=registry.findCapable(task.domain,task.operation,task.required_capabilities||[])\n        .filter(worker=>(activeByWorker.get(worker.worker_id)||0)<(Number.isInteger(worker.max_concurrency)?worker.max_concurrency:1));
      if(!candidates.length){const r=this._upsert(id,planId,{state:'PENDING',reason:'NO_CAPABLE_ONLINE_WORKER',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;}
      let selected=null,denied=null;
      for(const candidate of candidates){const decision=guardian.evaluate(planId,task,candidate);if(decision.allowed){selected=candidate;break;}denied=decision.reason;}
      if(!selected){const r=this._upsert(id,planId,{state:'BLOCKED',reason:denied||'GUARDIAN_DENIED',worker_id:null,lease:null});states.set(id,r.state);assignments.push(this._snapshot(r));continue;}
      const r=this._upsert(id,planId,{state:'READY',reason:'GUARDIAN_APPROVED',worker_id:selected.worker_id,lease:null});
      r.attempt+=1;r.lease={lease_id:crypto.randomBytes(32).toString('hex'),issued_at:timestamp,expires_at:timestamp+this.leaseMs};\n      activeByWorker.set(selected.worker_id,(activeByWorker.get(selected.worker_id)||0)+1);
      states.set(id,r.state);assignments.push(this._snapshot(r));
    }
    this.planTasks.set(planId,order);
    return {plan_id:planId,status:assignments.some(a=>a.state==='BLOCKED')?'BLOCKED':assignments.some(a=>a.state==='PENDING')?'PENDING':assignments.some(a=>a.state==='CANCELLED')?'CANCELLED':'READY',assignments};
  }
  _upsert(id,planId,values){let r=this.tasks.get(id);if(!r){r={task_id:id,plan_id:planId,state:'PENDING',reason:null,worker_id:null,attempt:0,lease:null,result:null};this.tasks.set(id,r);}Object.assign(r,values);return r;}
  _snapshot(r){return {task_id:r.task_id,plan_id:r.plan_id,state:r.state,reason:r.reason,worker_id:r.worker_id,attempt:r.attempt,lease:r.lease?{...r.lease}:null,result:r.result?{...r.result}:null};}
  cancel(task_id){const r=this.tasks.get(task_id);if(!r)throw new SchedulerError('UNKNOWN_TASK','task is not scheduled');r.state='CANCELLED';r.reason='CANCELLED_BY_REQUEST';r.lease=null;r.worker_id=null;return this._snapshot(r);}
  complete(task_id,result,credentials={}){
    const r=this.tasks.get(task_id);
    if(!r)throw new SchedulerError('UNKNOWN_TASK','task is not scheduled');
    if(!result||typeof result!=='object'||Array.isArray(result)||typeof result.outputHash!=='string'||!/^[a-f0-9]{64}$/i.test(result.outputHash)||!VALID_PROVENANCE.has(result.provenance))throw new SchedulerError('INVALID_RESULT','complete requires a SHA-256 outputHash and valid provenance');
    if(r.state!=='READY'||!r.lease)throw new SchedulerError('TASK_NOT_LEASED','task must hold an active lease before completion');
    if(!credentials||credentials.worker_id!==r.worker_id||credentials.lease_id!==r.lease.lease_id)throw new SchedulerError('LEASE_MISMATCH','completion requires the assigned worker identity and exact lease capability');
    if(r.lease.expires_at<=this.clock()){r.state='PENDING';r.reason='LEASE_EXPIRED';r.worker_id=null;r.lease=null;throw new SchedulerError('LEASE_EXPIRED','task lease expired before completion');}
    r.state='COMPLETED';r.reason='RESULT_ACCEPTED';r.result={outputHash:result.outputHash.toLowerCase(),provenance:result.provenance};r.lease=null;return this._snapshot(r);
  }
  get(task_id){const r=this.tasks.get(task_id);return r?this._snapshot(r):null;}
}
module.exports={DeterministicScheduler,SchedulerError,topoSort,LEASE_MS,VALID_PROVENANCE};
