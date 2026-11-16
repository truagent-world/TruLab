/* Exercise the actual UI handlers without browser packages or private traces. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
class Element{
 constructor(tag){this.tag=tag;this.children=[];this.parentElement=null;this.dataset={};this.attrs={};this.style={};this.handlers={};this.scrollLeft=0;this.scrollTop=0;this.open=false;this.value='';this.top=0;this.clientWidth=1000;}
 append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
 replaceChildren(...nodes){for(const n of this.children)n.parentElement=null;this.children=[];this.append(...nodes);}
 remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(n=>n!==this);this.parentElement=null;}
 add(n){this.append(n);}setAttribute(k,v){this.attrs[k]=String(v);}
 addEventListener(type,fn){(this.handlers[type]??=[]).push(fn);}
 click(){for(const fn of this.handlers.click||[])fn({preventDefault(){},target:this});}
 focus(){document.activeElement=this;}
 get isConnected(){return this===document.body||!!this.parentElement?.isConnected;}
 getBoundingClientRect(){return{top:this.top,width:1000};}
 matches(s){return s[0]==='.'?this.className?.split(' ').includes(s.slice(1)):s==='[data-invocation-toggle]'?!!this.dataset.invocationToggle:this.tag===s;}
 querySelectorAll(s){return this.children.flatMap(n=>[...(n.matches(s)?[n]:[]),...n.querySelectorAll(s)]);}
 querySelector(s){return this.querySelectorAll(s)[0]||null;}
}
const document={body:new Element('body'),activeElement:null,addEventListener(){},createElement:tag=>new Element(tag),createTextNode:text=>Object.assign(new Element('text'),{textContent:text})};
const ids=new Map([...fs.readFileSync(path.join(__dirname,'index.html'),'utf8').matchAll(/id="([^"]+)"/g)].map(m=>[m[1],new Element('div')]));
document.getElementById=id=>ids.get(id);
for(const el of ids.values())document.body.append(el);
const board=new Element('section');board.className='board';document.body.append(board);
document.querySelector=s=>document.body.querySelector(s);document.querySelectorAll=s=>document.body.querySelectorAll(s);
const window={scrollX:25,scrollY:700,addEventListener(){},scrollTo({left,top}){this.scrollX=left;this.scrollY=top;}};
const drawnLinks=[];
const ctx=vm.createContext({document,window,console,Option:function(text,value){return Object.assign(new Element('option'),{textContent:text,value});},
 TraceModel:require('./trace-model.js'),MessageLinks:{},TraceIntegrity:{},CanvasNavigation:require('./canvas-navigation.js'),
 MazeTimeline:{render(){},seek(){},drawLinks(links){drawnLinks.splice(0,drawnLinks.length,...links);return{hidden:0};}},fetch:()=>new Promise(()=>{}),requestAnimationFrame:fn=>fn()});
vm.runInContext(fs.readFileSync(path.join(__dirname,'viewer-ui.js'),'utf8'),ctx);
const event=(id,inv)=>({event_id:id,run_id:'r',invocation_id:inv,agent_id:'stock',occurred_at:'2026-01-01T00:00:00Z',data:{prompt:'input'}});
const tool={e:event('tool','sender'),track:'action',cat:'file_read',label:'读取库存',start:10,stop:11,events:[],statuses:[],input:{},result:{diffs:[],stdout:'stock: 10'}};
const model={e:event('model','sender'),track:'model',cat:'model',label:'模型调用',start:12,stop:13,events:[],statuses:[],tools:[tool]};
const call={e:event('start','sender'),track:'execution',cat:'execute',label:'发送执行',start:1,stop:20,events:[],statuses:[],tools:[tool],nativeSteps:[model]};
const targets=['a','b'].map((id,n)=>({...call,e:event(id,id),label:'接收执行 '+id,start:30+n,tools:[],nativeSteps:[]}));
const links=targets.map((t,n)=>({link_id:'l'+n,message_key:'m',message_id:'message',source_agent_id:'sales',source_run_id:'r',source_invocation_id:'sender',target_agent_id:'stock',target_run_id:'r',target_invocation_id:t.e.invocation_id,context_event_id:t.e.event_id,context_prepared_at:t.e.occurred_at,evidence:{included_record:{seq:n}},semantics:'已记录'}));
const message={key:'m',id:'message',seq:1,body:'库存查询',event:event('message','sender'),events:[],consumers:links};
const item={e:message.event,message,track:'message',cat:'message_send',label:'库存消息',start:21,stop:21,events:[],statuses:[]};
call.messages=[message];
ctx.fixture={call,tool,model,targets,message,item,links};
vm.runInContext('trace={events:fixture.targets.map(t=>t.e)};projection={items:[fixture.call,fixture.tool,fixture.model,fixture.item,...fixture.targets],files:[]};linkData={messages:[fixture.message],links:fixture.links};',ctx);
const run=code=>vm.runInContext(code,ctx),body=ids.get('detail-body');
const summary=panel=>panel.children[0],content=panel=>panel.children[1];
const named=(root,text)=>root.querySelectorAll('details').find(p=>summary(p).children[0]?.textContent===text);
const click=panel=>summary(panel).click();
run('show(fixture.item);show(fixture.tool)');
assert.equal(body.children.length,2);const [msgPanel,toolPanel]=body.children;
assert(!msgPanel.open&&toolPanel.open,'selecting B folds the previous top-level detail');
click(msgPanel);assert(msgPanel.open&&toolPanel.open,'manually opening a disclosure remains independent');
const receiveCards=content(msgPanel).querySelectorAll('details').filter(p=>p.dataset.recordKey?.includes('dependency'));
assert.equal(receiveCards.length,2);click(receiveCards[0]);click(receiveCards[1]);
assert(receiveCards.every(p=>p.open),'both recipients remain independently open');
const receiver=named(content(receiveCards[0]),'接收执行 · stock · T+0.030s');
assert(receiver);click(receiver);
const preservedBody=content(receiver);click(receiveCards[1]);
assert(!receiveCards[1].open&&receiveCards[0].open&&receiver.open,'closing a sibling preserves nested content');
click(msgPanel);assert(!msgPanel.open&&toolPanel.open);click(msgPanel);
assert(receiver.open&&content(receiver)===preservedBody,'reopening keeps child state and DOM');
run('show(fixture.item)');assert.equal(body.children.length,2,'same top-level record is reused');
assert(msgPanel.open&&!toolPanel.open&&receiver.open,'reselecting A restores its retained child state and folds B');
run('show(fixture.call)');const callPanel=body.children[2];
assert(callPanel.open&&!msgPanel.open&&!toolPanel.open,'selecting a new execution folds all previous top-level details');
const tools=content(callPanel).querySelectorAll('details').filter(p=>p.dataset.recordKey?.includes('action'));
const models=content(callPanel).querySelectorAll('details').filter(p=>p.dataset.recordKey?.includes('model'));
assert.equal(tools.length,1);assert.equal(models.length,1);click(tools[0]);click(models[0]);
assert(tools[0].open&&models[0].open&&callPanel.open,'tools/models do not replace their parent or siblings');
const raw=named(content(tools[0]),'原始 JSON · 保留原事件与 ID');click(raw);
click(models[0]);assert(raw.open,'raw JSON remains open when another block closes');
run('show(fixture.item);show(fixture.call)');
assert(callPanel.open&&!msgPanel.open&&tools[0].open&&raw.open,'switching away and back preserves expanded tool and raw evidence');
content(callPanel).scrollTop=50;content(callPanel).scrollLeft=7;
const close=content(tools[0]).children.at(-1);close.click();
assert(!tools[0].open&&document.activeElement===summary(tools[0]));
assert.equal(content(callPanel).scrollTop,50);assert.equal(content(callPanel).scrollLeft,7);
assert.deepEqual([window.scrollX,window.scrollY],[25,700],'toggles keep document viewport');
ctx.anchor=summary(callPanel);ctx.scroller=content(callPanel);
run('preserveViewport(()=>{anchor.top+=80;scroller.scrollTop=0;},anchor)');
assert.equal(window.scrollY,780,'layout changes above the clicked anchor are compensated');
run('showGroup([fixture.tool,fixture.model]);show(fixture.item)');
assert.equal(body.children.length,4,'opening another record keeps the grouped choices');
const group=body.children[3];assert(!group.open&&msgPanel.open);assert.equal(content(group).querySelectorAll('details').length,2);
run('showGroup([fixture.tool,fixture.model])');assert(group.open&&!msgPanel.open,'reselecting a group reopens it without replacing its choices');
run('toggleInvocation(fixture.call);toggleInvocation(fixture.targets[0])');
assert.equal(run('expanded.size'),2,'multiple timeline executions can still be expanded');
assert(!callPanel.open&&!group.open&&body.children.at(-1).open,'timeline expansion selects the matching detail only');
const immutable=JSON.stringify(ctx.fixture);click(msgPanel);click(msgPanel);assert.equal(JSON.stringify(ctx.fixture),immutable);
console.log('PASS: selected top-level detail, independent recipients/tools/models, retained child state, grouped choices, multiple timeline expansions, stable viewport and unchanged evidence');
run('edgeSelection=null;drawDependencies()');
assert.equal(drawnLinks.length,0);assert(ids.get('dependency-controls').hidden);
const allLinks=ids.get('all-links');
const setAll=value=>{allLinks.checked=value;for(const fn of allLinks.handlers.change)fn();};
setAll(true);
assert.equal(drawnLinks.length,2,'all links work without a selected record');
assert(!ids.get('dependency-controls').hidden&&ids.get('incoming').hidden&&ids.get('outgoing').hidden);
run('show(fixture.targets[0])');assert.equal(drawnLinks.length,2,'selecting a record does not exit all-links mode');
setAll(false);assert.equal(drawnLinks.length,1);assert.equal(drawnLinks[0].link_id,'l0');
assert(!ids.get('incoming').hidden&&!ids.get('outgoing').hidden,'selected-link controls return when unchecked');
ids.get('outgoing').click();assert.equal(drawnLinks.length,0);
run('show(fixture.call)');assert.equal(drawnLinks.length,2,'outgoing selection still works');
setAll(true);ids.get('clear-links').click();
assert.equal(allLinks.checked,false);assert.equal(drawnLinks.length,0);assert(ids.get('dependency-controls').hidden);
setAll(true);run('render()');assert.equal(drawnLinks.length,2,'redrawing after zoom/filtering keeps all-links mode');
assert.deepEqual([window.scrollX,window.scrollY],[25,780],'changing line visibility preserves viewport');
console.log('PASS: all links without selection, selection persistence, restore incoming/outgoing, clear and redraw');
