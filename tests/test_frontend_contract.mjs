import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {openLibraryDraft} from '../docs/builder/openlibrary.mjs';
import {serialize, validate} from '../docs/builder/model.mjs';

const root = new URL('../', import.meta.url);
const manifest = JSON.parse(readFileSync(new URL('scenarios/openlibrary_sampled/scenario.json', root)));
const bundled = JSON.parse(readFileSync(new URL('docs/builder/presets/openlibrary/manifest.json', root)));
assert.deepEqual(bundled.manifest, manifest, 'Static preset must match the current backend');
for (const file of bundled.files) {
  assert.deepEqual(readFileSync(new URL('docs/builder/presets/openlibrary/'+file, root)),
    readFileSync(new URL('scenarios/openlibrary_sampled/'+file, root)), file);
}
const draft = openLibraryDraft(manifest);
draft.tasks = structuredClone(draft.libraryTasks);
const files = new Map([['database', {name: 'openlibrary.sqlite'}]]);
assert.deepEqual(validate(draft, files), []);
const result = serialize(draft, files);
assert.deepEqual(result.config.world, manifest.config.world);
assert.deepEqual(result.config.task_machine, {...manifest.config.task_machine, max_claims_per_turn: draft.maxClaims});
assert.equal(result.schema_version, '3.0');
assert.ok(!('outputs' in result) && !('groups' in result.config));
assert.deepEqual(result.config.channels, manifest.config.channels);
assert.deepEqual(result.config.tasks, manifest.config.tasks.map((task,i)=>({...task,ref:'initial-'+i})));
assert.deepEqual(result.config.events, manifest.config.events.map(event=>({...event,
  actions:event.actions.map((action,i)=>action.type==='task_create'?{...action,ref:event.id+'-'+i}:action)})));
const timedTask = draft.tasks.pop();
const edited = serialize(draft, files);
assert.ok(!edited.config.events.flatMap(e=>e.actions).some(a=>a.title===timedTask.title));
assert.ok(result.config.tasks.every(task => !('assignee' in task) && task.eligible.length));
assert.ok(!JSON.stringify(result).includes('world list_changes'));
const simple = {...draft, preset:null, libraryTasks:[], channels:[], events:[], outputs:[],
  groups:[], agents:[{id:'a',name:'Editor',role:'',groups:[]}],
  tasks:[{id:'review',title:'审阅',instruction:'检查引用',agents:[]}]};
assert.deepEqual(validate(simple,new Map()),[]);
const solo=serialize(simple,new Map());
assert.equal(solo.description,simple.briefing);
assert.equal(solo.config.tasks[0].assignee,'Editor');
assert.ok(!solo.config.world);
simple.agents.push({id:'b',name:'Reviewer',role:'',groups:[]});
const task=simple.tasks[0];
Object.assign(task,{allAgents:true,acceptance:'附来源',collectFile:true,deliveryName:'review.csv'});
let config=serialize(simple,new Map()).config;
assert.deepEqual(config.tasks[0].eligible,['*']);
assert.ok(config.tasks[0].instruction.includes('附来源'));
assert.deepEqual(config.world.workspaces.delivery_review.artifacts.submit_by,['*']);
Object.assign(task,{assignment:'direct',assigneeId:'b'});
config=serialize(simple,new Map()).config;
assert.equal(config.tasks[0].assignee,'Reviewer');
assert.ok(!('eligible' in config.tasks[0]));
Object.assign(task,{assignment:'eligible',allAgents:false,agents:['a']});
assert.deepEqual(serialize(simple,new Map()).config.tasks[0].eligible,['Editor']);
simple.agents[1].enabled=false;
simple.events=['agent_wake','agent_suspend'].map((type,i)=>({id:'event'+i,seconds:10+i,type,agentId:'b'}));
assert.deepEqual(validate(simple,new Map()),[]);
config=serialize(simple,new Map()).config;
assert.equal(config.agents[1].enabled,false);
assert.deepEqual(config.events.map(e=>e.actions),[
  [{type:'agent_wake',agent:'Reviewer'}],[{type:'agent_suspend',agent:'Reviewer'}]]);
simple.events[0].agentId='missing';
assert.ok(validate(simple,new Map()).some(e=>e.target==='event0'));
const scheduled={...task,id:'created',type:'task_create',seconds:20,title:task.title};
const update={id:'notice',type:'task_update',seconds:5,taskId:'created',body:'请使用修正后的数量。'};
simple.events=[update,scheduled];
assert.deepEqual(validate(simple,new Map()),[]);
scheduled.title='更新后的任务标题';
config=serialize(simple,new Map()).config;
assert.deepEqual(config.events[0].actions,[{type:'task_update',task:'created',body:update.body}]);
assert.equal(config.events[1].actions[0].ref,'created');
simple.events=[update];
assert.ok(validate(simple,new Map()).some(error=>error.target===update.id));
simple.events=[{...update,taskId:task.id,body:' '}];
assert.ok(validate(simple,new Map()).some(error=>error.target===update.id));
// Python also consumes this exact frontend payload through the current scenario loader.
if (process.argv.includes('--emit')) {
  draft.agents[0].enabled=false;
  draft.events=[{id:'notify',type:'task_update',seconds:2,taskId:draft.tasks[0].id,body:'更新'}, {id:'activate',seconds:1,type:'agent_wake',agentId:draft.agents[0].id}];
  process.stdout.write(JSON.stringify(serialize(draft,files)));
}
else console.log('PASS: frontend preset, assets, permissions, task fields and output paths match current backend');
