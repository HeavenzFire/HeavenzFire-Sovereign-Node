'use strict';
const fs=require('node:fs');
const path=require('node:path');
const ALLOWED_OPERATIONS=new Set(['bell-ghz','laplace-div','hfwbc-compress','gyroid-3d','vortex-loop','grant-exact','provenance-hash','pixel-render','verify','inference.chat']);
class Guardian {
  constructor(options={}) { this.filePath=options.filePath?path.resolve(options.filePath):null; this.clock=typeof options.clock==='function'?options.clock:Date.now; this.decisions=[]; }
  _record(d) {
    this.decisions.push(d);
    if(this.filePath){fs.mkdirSync(path.dirname(this.filePath),{recursive:true});fs.appendFileSync(this.filePath,JSON.stringify(d)+'\n',{encoding:'utf8',mode:0o600});}
    return {...d};
  }
  evaluate(plan_id,task,worker) {
    const task_id=task&&typeof task.task_id==='string'?task.task_id:null;
    let allowed=false,reason='INVALID_CONTRACT';
    if(task && typeof task==='object' && !Array.isArray(task) && ['task_id','domain','operation'].every(k=>typeof task[k]==='string'&&task[k].trim())){
      const inputs=task.inputs&&typeof task.inputs==='object'&&!Array.isArray(task.inputs)?task.inputs:{};
      if(!ALLOWED_OPERATIONS.has(task.operation)) reason='OPERATION_NOT_ALLOWLISTED';
      else if(task.exec_as_command===true||inputs.exec_as_command===true) reason='MODEL_OUTPUT_CANNOT_BE_COMMAND';
      else if(task.energy_claimed===true||inputs.energy_claimed===true){
        const m=task.energy_measurement||inputs.energy_measurement;
        if(!m||m.measured!==true||typeof m.value!=='number'||!Number.isFinite(m.value)||m.value<0||typeof m.unit!=='string'||!m.unit.trim()) reason='ENERGY_CLAIM_WITHOUT_MEASUREMENT';
        else if(!worker||typeof worker.worker_id!=='string'||worker.state!=='ONLINE') reason='UNKNOWN_WORKER';
        else {allowed=true;reason='GUARDIAN_APPROVED';}
      } else if(!worker||typeof worker.worker_id!=='string'||worker.state!=='ONLINE') reason='UNKNOWN_WORKER';
      else if(task.operation==='inference.chat' && !(typeof task.model==='string'&&task.model.trim()) && !(typeof inputs.model==='string'&&inputs.model.trim())) reason='INFERENCE_MODEL_REQUIRED';
      else {allowed=true;reason='GUARDIAN_APPROVED';}
    }
    return this._record({plan_id:typeof plan_id==='string'&&plan_id?plan_id:'unknown-plan',task_id,allowed,reason,timestamp:this.clock()});
  }
  history(){return this.decisions.map(d=>({...d}));}
}
module.exports={Guardian,ALLOWED_OPERATIONS};
