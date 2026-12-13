const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');global.MazeCore=require('./vendor/dsh-maze-core.js');global.TraceModel=require('./trace-model.js');const renderer=require('./maze-renderer.js');
assert.equal(MazeCore.progress(5,0,10),.5);assert.equal(MazeCore.progress(0,0,0),1);assert.equal(MazeCore.argSimilarity('read a.txt','read a.txt'),1);
const f={start:1000,stop:1500,error:true,e:{data:{name:'read'}},input:{path:'a.txt'}},success={...f,start:2000,stop:2100,error:false};
let chains=renderer.failureChains([f,success]);assert.equal(chains.length,1);assert.equal(chains[0].mode,'identical');assert.equal(chains[0].successful,success);
chains=renderer.failureChains([f]);assert.equal(chains[0].successful,null);assert.equal(chains[0].mode,'none');
if(fs.existsSync(path.join(__dirname,'../../../trace-exports/warehouse-v2-merged.json'))){
const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../../../trace-exports/warehouse-v2-merged.json')));const projected=TraceModel.project(data.events);const failures=projected.items.filter(i=>i.track==='execution').flatMap(i=>renderer.failureChains(i.tools));assert.equal(failures.length,2);assert(failures.every(f=>f.successful));}
console.log('PASS: borrowed similarity/recovery rules; progress geometry; unresolved failures; two real failed detours');
