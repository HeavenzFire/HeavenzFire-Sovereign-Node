'use strict';
const fs = require('node:fs');
const path = require('node:path');
const SUSPECT_AFTER_MS = 90_000;
const OFFLINE_AFTER_MS = 180_000;
class WorkerRegistryError extends Error {
  constructor(code, message) { super(message); this.name='WorkerRegistryError'; this.code=code; }
}
function cleanStringList(value, field, required=true) {
  if (!Array.isArray(value) || (required && value.length===0) || value.length>64) throw new WorkerRegistryError('INVALID_WORKER',field+' must be an array of 1..64 strings');
  const out=[];
  for (const item of value) {
    if (typeof item!=='string' || !item.trim() || item.length>128) throw new WorkerRegistryError('INVALID_WORKER',field+' entries must be non-empty strings');
    out.push(item.trim());
  }
  return [...new Set(out)].sort();
}
class WorkerRegistry {
  constructor(options={}) {
    this.filePath=options.filePath?path.resolve(options.filePath):null;
    this.clock=typeof options.clock==='function'?options.clock:Date.now;
    this.workers=new Map();
    if (this.filePath && fs.existsSync(this.filePath)) this._replay();
  }
  _append(event) {
    if (!this.filePath) return;
    fs.mkdirSync(path.dirname(this.filePath),{recursive:true});
    fs.appendFileSync(this.filePath,JSON.stringify(event)+'\n',{encoding:'utf8',mode:0o600});
  }
  _replay() {
    for (const line of fs.readFileSync(this.filePath,'utf8').split(/\r?\n/).filter(Boolean)) {
      let event; try { event=JSON.parse(line); } catch { continue; }
      if (event?.type==='worker-upsert' && event.worker && typeof event.worker.worker_id==='string') { if(!Number.isInteger(event.worker.max_concurrency))event.worker.max_concurrency=1; this.workers.set(event.worker.worker_id,event.worker); }
    }
  }
  register(worker_id,capabilities,domains=[],options={}) {
    if (typeof worker_id!=='string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(worker_id)) throw new WorkerRegistryError('INVALID_WORKER','worker_id is required and must be a valid identifier');
    const caps=cleanStringList(capabilities,'capabilities');
    const domainList=cleanStringList(domains,'domains',false);
    const hasCapacity=options&&Object.prototype.hasOwnProperty.call(options,'max_concurrency');
    const maxConcurrency=hasCapacity?options.max_concurrency:1;
    if(!Number.isInteger(maxConcurrency)||maxConcurrency<1||maxConcurrency>64)throw new WorkerRegistryError('INVALID_WORKER','max_concurrency must be an integer from 1 to 64');
    const timestamp=this.clock(), prior=this.workers.get(worker_id);
    const worker={worker_id,capabilities:caps,domains:domainList,max_concurrency:maxConcurrency,state:'ONLINE',registered_at:prior?prior.registered_at:timestamp,last_heartbeat:timestamp,missed_heartbeats:0};
    this.workers.set(worker_id,worker); this._append({type:'worker-upsert',worker});
    return {...worker,capabilities:[...caps],domains:[...domainList]};
  }
  heartbeat(worker_id) {
    const worker=this.workers.get(worker_id);
    if (!worker) throw new WorkerRegistryError('UNKNOWN_WORKER','worker is not registered');
    worker.last_heartbeat=this.clock(); worker.state='ONLINE'; worker.missed_heartbeats=0;
    this._append({type:'worker-upsert',worker}); return {...worker};
  }
  sweep(timestamp=this.clock()) {
    const counts={ONLINE:0,SUSPECT:0,OFFLINE:0,offlineWorkers:[]};
    for (const worker of [...this.workers.values()].sort((a,b)=>a.worker_id.localeCompare(b.worker_id))) {
      const age=Math.max(0,timestamp-worker.last_heartbeat);
      const state=age>OFFLINE_AFTER_MS?'OFFLINE':age>SUSPECT_AFTER_MS?'SUSPECT':'ONLINE';
      const changed=worker.state!==state; worker.state=state;
      worker.missed_heartbeats=state==='ONLINE'?0:Math.max(1,Math.floor(age/SUSPECT_AFTER_MS));
      counts[state]++; if(state==='OFFLINE')counts.offlineWorkers.push(worker.worker_id);
      if(changed || state!=='ONLINE')this._append({type:'worker-upsert',worker});
    }
    return counts;
  }
  findCapable(domain,operation,capabilities=[]) {
    const required=cleanStringList(capabilities,'required capabilities',false);
    return [...this.workers.values()].filter(w=>w.state==='ONLINE' && w.domains.includes(domain) && w.capabilities.includes(operation) && required.every(c=>w.capabilities.includes(c)))
      .sort((a,b)=>a.worker_id.localeCompare(b.worker_id))
      .map(w=>({...w,capabilities:[...w.capabilities],domains:[...w.domains]}));
  }
  get(worker_id) { const w=this.workers.get(worker_id); return w?{...w,capabilities:[...w.capabilities],domains:[...w.domains]}:null; }
  list() { return [...this.workers.keys()].sort().map(id=>this.get(id)); }
}
module.exports={WorkerRegistry,WorkerRegistryError,SUSPECT_AFTER_MS,OFFLINE_AFTER_MS};
