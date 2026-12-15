/* Exercise the actual UI handlers without browser packages or private traces. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
class Element{
 constructor(tag){this.tag=tag;this.children=[];this.parentElement=null;this.dataset={};this.attrs={};this.style={};this.handlers={};this.scrollLeft=0;this.scrollTop=0;this.open=false;this.value='';this.top=0;this.clientWidth=1000;}
 append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
 prepend(...nodes){for(const n of nodes)n.remove();for(const n of nodes)n.parentElement=this;this.children.unshift(...nodes);}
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
const document={documentElement:{dataset:{}},body:new Element('body'),activeElement:null,addEventListener(){},createElement:tag=>new Element(tag),createTextNode:text=>Object.assign(new Element('text'),{textContent:text})};
const ids=new Map([...fs.readFileSync(path.join(__dirname,'index.html'),'utf8').matchAll(/id="([^"]+)"/g)].map(m=>[m[1],new Element('div')]));
document.getElementById=id=>ids.get(id);
for(const el of ids.values())document.body.append(el);
const board=new Element('section');board.className='board';document.body.append(board);
document.querySelector=s=>document.body.querySelector(s);document.querySelectorAll=s=>document.body.querySelectorAll(s);
const window={scrollX:25,scrollY:700,addEventListener(){},scrollTo({left,top}){this.scrollX=left;this.scrollY=top;}};
const drawnLinks=[],renderedOptions=[],markedRecords=[];let drawnLinkSelect;
const ctx=vm.createContext({document,window,console,location:{hash:"",search:""},URLSearchParams,Option:function(text,value){return Object.assign(new Element('option'),{textContent:text,value});},
 TraceModel:require('./trace-model.js'),MessageLinks:{},TraceIntegrity:{},CanvasNavigation:require('./canvas-navigation.js'),
 MazeTimeline:{markSelection(items){markedRecords.splice(0,markedRecords.length,...items);return[];},render(options){renderedOptions.push(options);},seek(){},drawLinks(links,onSelect){drawnLinkSelect=onSelect;drawnLinks.splice(0,drawnLinks.length,...links);return{hidden:0};}},fetch:()=>new Promise(()=>{}),requestAnimationFrame:fn=>fn()});
vm.runInContext(fs.readFileSync(path.join(__dirname,'viewer-ui.js'),'utf8'),ctx);
const event=(id,inv)=>({event_id:id,run_id:'r',invocation_id:inv,agent_id:'stock',occurred_at:'2026-01-01T00:00:00Z',data:{prompt:'input'}});
const tool={e:event('tool','sender'),track:'action',cat:'file_read',label:'Read stock',start:10,stop:11,events:[],statuses:[],input:{},result:{diffs:[],stdout:'stock: 10'}};
const model={e:event('model','sender'),track:'model',cat:'model',label:'Model call',start:12,stop:13,events:[],statuses:[],tools:[tool]};
const call={e:event('start','sender'),track:'execution',cat:'execute',label:'Send execution',start:1,stop:20,events:[],statuses:[],tools:[tool],nativeSteps:[model]};
const targets=['a','b'].map((id,n)=>({...call,e:event(id,id),label:'Receive execution '+id,start:30+n,tools:[],nativeSteps:[]}));
const links=targets.map((t,n)=>({link_id:'l'+n,message_key:'m',message_id:'message',source_agent_id:'sales',source_run_id:'r',source_invocation_id:'sender',target_agent_id:'stock',target_run_id:'r',target_invocation_id:t.e.invocation_id,context_event_id:t.e.event_id,context_prepared_at:t.e.occurred_at,evidence:{included_record:{seq:n}},semantics:'Recorded'}));
const message={key:'m',id:'message',seq:1,body:'Stock query',event:event('message','sender'),events:[],consumers:links};
const item={e:message.event,message,track:'message',cat:'message_send',label:'Stock message',start:21,stop:21,events:[],statuses:[]};
call.messages=[message];
ctx.fixture={call,tool,model,targets,message,item,links};
vm.runInContext('trace={events:fixture.targets.map(t=>t.e)};projection={events:[],items:[fixture.call,fixture.tool,fixture.model,fixture.item,...fixture.targets],files:[]};linkData={messages:[fixture.message],links:fixture.links};',ctx);
const run=code=>vm.runInContext(code,ctx),body=ids.get('detail-body');
const summary=panel=>panel.children[0],content=panel=>panel.children[1];
const named=(root,text)=>root.querySelectorAll('details').find(p=>summary(p).children[0]?.textContent===text);
const click=panel=>summary(panel).click();
run('show(fixture.item);show(fixture.tool)');
assert.equal(body.children.length,2);const [toolPanel,msgPanel]=body.children;
assert(!msgPanel.open&&toolPanel.open,'selecting B folds the previous top-level detail');
click(msgPanel);assert(msgPanel.open&&toolPanel.open,'manually opening a disclosure remains independent');
const receiveCards=content(msgPanel).querySelectorAll('details').filter(p=>p.dataset.recordKey?.includes('dependency'));
assert.equal(receiveCards.length,2);click(receiveCards[0]);click(receiveCards[1]);
assert(receiveCards.every(p=>p.open),'both recipients remain independently open');
const receiver=named(content(receiveCards[0]),'Receiving execution · stock · T+0.030s');
assert(receiver);click(receiver);
const preservedBody=content(receiver);click(receiveCards[1]);
assert(!receiveCards[1].open&&receiveCards[0].open&&receiver.open,'closing a sibling preserves nested content');
click(msgPanel);assert(!msgPanel.open&&toolPanel.open);click(msgPanel);
assert(receiver.open&&content(receiver)===preservedBody,'reopening keeps child state and DOM');
run('show(fixture.item)');assert.equal(body.children.length,2,'same top-level record is reused');
assert(msgPanel.open&&!toolPanel.open&&receiver.open,'reselecting A restores its retained child state and folds B');
assert.equal(body.children[0],msgPanel,'reselection moves the same panel to the first position');
run('show(fixture.call)');const callPanel=body.children[0];
assert(callPanel.open&&!msgPanel.open&&!toolPanel.open,'selecting a new execution folds all previous top-level details');
const tools=content(callPanel).querySelectorAll('details').filter(p=>p.dataset.recordKey?.includes('action'));
const models=content(callPanel).querySelectorAll('details').filter(p=>p.dataset.recordKey?.includes('model'));
assert.equal(tools.length,1);assert.equal(models.length,1);click(tools[0]);click(models[0]);
assert(tools[0].open&&models[0].open&&callPanel.open,'tools/models do not replace their parent or siblings');
const raw=named(content(tools[0]),'Raw JSON · original events and IDs preserved');click(raw);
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
const group=body.children[1];assert(!group.open&&msgPanel.open);assert.equal(content(group).querySelectorAll('details').length,2);
run('showGroup([fixture.tool,fixture.model])');assert(group.open&&!msgPanel.open,'reselecting a group reopens it without replacing its choices');
run('toggleInvocation(fixture.call);toggleInvocation(fixture.targets[0])');
assert.equal(run('expanded.size'),2,'multiple timeline executions can still be expanded');
assert(!callPanel.open&&!group.open&&body.children[0].open,'timeline expansion selects the matching detail only');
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

// Every selectable endpoint defaults to its full neighborhood, independent of the previous direction.
setAll(false);ids.get('clear-links').click();run('show(fixture.call)');
assert.equal(drawnLinks.length,2,'sender with no incoming messages still shows its outgoing links');
ids.get('outgoing').click();run('show(fixture.targets[0])');
assert.equal(drawnLinks.length,1,'receiver resets an old outgoing-only selection');
run('showGroup([fixture.item,fixture.targets[0]])');
assert.equal(drawnLinks.length,2,'cluster selection includes all represented records without duplicate edges');
run('showDependency(fixture.links[1])');
assert.equal(drawnLinks.length,1);assert.equal(drawnLinks[0].link_id,'l1','edge detail keeps the exact selected edge');
click(callPanel);
assert.equal(drawnLinks.length,2,'opening or closing an existing detail selects its message links');
click(receiveCards[0]);assert.equal(drawnLinks.length,1);assert.equal(drawnLinks[0].link_id,'l0');
click(group);assert.equal(drawnLinks.length,2,'reopening a grouped detail restores its links');
run('toggleInvocation(fixture.call)');assert.equal(drawnLinks.length,2,'collapsing timeline children still selects the execution links');
console.log('PASS: sender, receiver, clustered records, exact edge, nested details and collapse all select their links');

const contextTimes=run('dependencyTimes(fixture.links[0])');assert.equal(contextTimes.left,21);assert.equal(contextTimes.right,30);assert.equal(contextTimes.delta,9);assert(contextTimes.leftLabel.includes('First observed'));
const publicationTimes=run("dependencyTimes(fixture.links[0],'publication')");assert.equal(publicationTimes.left,1);assert.equal(publicationTimes.right,21);assert.equal(publicationTimes.delta,20);
assert.equal(run('dependencyTimes({...fixture.links[0],target_invocation_id:"missing",context_prepared_at:null}).delta'),null);
assert(run('formatDelta(null)').includes('not recorded'));
run('showDependency(fixture.links[0],"publication")');assert.equal(drawnLinks.length,2,'publication segment selection retains all recorded consumers');
run('showDependency(fixture.links[0])');assert.equal(drawnLinks.length,1);
assert(run('selected.description').includes('0.009 s'),'clicking a link shows a readable timing summary immediately');
const file={key:'f',path:'/shared/report.md',agents:['a','b'],operations:[{...tool,end:{}},{...tool,e:event('second-file','a'),end:{},cat:'file_write',label:'Write',start:15}]};ctx.testFile=file;
run('showFileAssociation(testFile,testFile.operations)');const fullFileCard=body.children[0];run('showFileAssociation(testFile,[testFile.operations[0]])');assert.notEqual(body.children[0],fullFileCard,'file summary and one-operation edge keep distinct details');
assert.equal(drawnLinks.length,0,'file associations are not mistaken for message causal links');
console.log('PASS: exact message endpoint deltas, observation labels, unknown timestamps and independently readable file edges');

// All-file mode is independent of message selection and remembers the focused file.
ctx.testFile2={...file,key:'f2',path:'/shared/other.md'};
ctx.privateFile={...file,key:'private',agents:['a']};
run('projection.files=[testFile,testFile2,privateFile];selectedFile=testFile.key;renderFiles();render()');
assert.equal(renderedOptions.at(-1).files.length,1);
const allFiles=ids.get('all-file-links');
const setAllFiles=value=>{allFiles.checked=value;for(const fn of allFiles.handlers.change)fn();};
setAllFiles(true);assert.equal(renderedOptions.at(-1).files.length,2,'all shared files appear; private paths are not cross-agent associations');
assert(ids.get('graph-file').disabled,'single-file selector is disabled while all files are visible');
run('show(fixture.call);render()');assert.equal(renderedOptions.at(-1).files.length,2,'block selection preserves all-file mode');
setAllFiles(false);assert.equal(renderedOptions.at(-1).files[0].key,'f');assert(!ids.get('graph-file').disabled);
assert.deepEqual([window.scrollX,window.scrollY],[25,780],'file visibility and detail pinning retain the document viewport');
const html=fs.readFileSync(path.join(__dirname,'index.html'),'utf8');
assert(html.indexOf('class="detail"')<html.indexOf('class="object-browser"'),'selected detail appears directly below the chart, before file browsing');
console.log('PASS: all shared files toggle, focused file restored, selected detail moves first without duplication and retains viewport/child state');

// Clearing both edge types leaves the selected detail and its nested expansion state intact.
setAllFiles(true);setAll(true);run('show(fixture.call)');
const selectedPanel=body.children[0],openChildren=selectedPanel.querySelectorAll('details').filter(p=>p.open);
ids.get('clear-all-links').click();
assert.equal(drawnLinks.length,0);assert.equal(renderedOptions.at(-1).files.length,0);
assert(!allFiles.checked&&!allLinks.checked&&!ids.get('graph-file').disabled);
assert.equal(ids.get('graph-file').value,'');assert.equal(run('selectedFile'),'');
assert.equal(body.children[0],selectedPanel);assert(selectedPanel.open&&openChildren.every(p=>p.open));
assert.equal(run('selected'),null);assert(ids.get('record-detail').hidden&&ids.get('selection-preview').hidden&&ids.get('file-browser').hidden,'clear hides all selection details without deleting their DOM');
assert.deepEqual([window.scrollX,window.scrollY],[25,780]);
run('render()');assert.equal(drawnLinks.length,0);assert.equal(renderedOptions.at(-1).files.length,0,'redrawing keeps edges clear');
run('show(fixture.call)');assert.equal(drawnLinks.length,2,'selecting a block can show its message associations again');
console.log('PASS: clear all message/file edges, retain selected detail and child state, redraw and reselect');

assert(!ids.get('record-detail').hidden,'clicking a block shows its details again');
assert.equal(body.children[0],selectedPanel);assert(openChildren.every(p=>p.open),'reselecting preserves child state');
ids.get('clear-links').click();assert(ids.get('record-detail').hidden,'clearing a graph selection also hides details');
setAll(true);setAllFiles(true);assert(ids.get('record-detail').hidden,'showing lines alone does not open unrelated details');
run('showDependency(fixture.links[0])');assert(!ids.get('record-detail').hidden,'clicking a message edge opens details');
ids.get('clear-all-links').click();
run('showFileAssociation(testFile,testFile.operations)');assert(!ids.get('record-detail').hidden&&!ids.get('file-browser').hidden,'clicking a file edge opens details');
for(const id of ['record-detail','selection-preview','file-browser'])assert(new RegExp('<[^>]*id="'+id+'"[^>]* hidden').test(html),'details start hidden before the trace loads');
console.log('PASS: details hidden without selection, line toggles stay quiet, block/message/file selection reveals retained details');

// Exercise the callbacks wired to graph objects; nested detail disclosures keep their own behavior.
ids.get('clear-all-links').click();run('render()');
const graph=renderedOptions.at(-1);
graph.onSelect(call);const retainedGraphPanel=body.children[0];
graph.onSelect(call);assert.equal(run('selected'),null);assert(ids.get('record-detail').hidden);assert.equal(drawnLinks.length,0);
graph.onSelect(call);assert.equal(body.children[0],retainedGraphPanel);assert(!ids.get('record-detail').hidden);
graph.onSelect(targets[0]);assert.equal(run('selected'),targets[0],'another block switches rather than deselects');
graph.onSelect(targets[0]);assert(ids.get('record-detail').hidden);
setAll(true);drawnLinkSelect(links[0],'context');assert(!ids.get('record-detail').hidden);
drawnLinkSelect(links[0],'publication');assert(!ids.get('record-detail').hidden,'source and receiver segments are distinct choices');
drawnLinkSelect(links[0],'publication');assert(ids.get('record-detail').hidden);assert.equal(drawnLinks.length,2,'global message visibility survives deselection');
drawnLinkSelect(links[1],'context');drawnLinkSelect(links[0],'context');assert(!ids.get('record-detail').hidden,'different receivers remain distinct');
drawnLinkSelect(links[0],'context');assert(ids.get('record-detail').hidden);
setAllFiles(true);graph.onFileSelect(file,file.operations);assert(!ids.get('record-detail').hidden);
graph.onFileSelect(file,[file.operations[0]]);assert(!ids.get('record-detail').hidden,'file summary and an individual operation remain distinct');
graph.onFileSelect(file,[file.operations[0]]);assert(ids.get('record-detail').hidden);assert(allFiles.checked);
graph.onGroup([tool,model]);assert(!ids.get('record-detail').hidden);graph.onGroup([tool,model]);assert(ids.get('record-detail').hidden);
run('show(fixture.call);show(fixture.call)');assert(!ids.get('record-detail').hidden,'internal detail navigation does not acquire graph toggle behavior');
assert(openChildren.every(p=>p.open),'deselecting never destroys nested detail state');
assert.deepEqual([window.scrollX,window.scrollY],[25,780]);
console.log('PASS: second graph click deselects blocks, message segments, file edges and groups; other targets switch, global visibility and nested state survive');

// Top summaries select exactly the same records shown in the diagram and grouped details.
const clippedCalls=[call,...targets].map((c,n)=>({...c,statuses:[{label:'Model output truncated',tone:'warning'}],start:n+1}));
const failedTools=[tool,{...tool,e:event('failure2','a')}].map(t=>({...t,error:true,statuses:[{label:'Tool failed',tone:'error'}]}));
const restoredMessages=[item,{...item,e:event('restored2','a'),message:{...message,key:'restored2'}}].map(m=>({...m,message:{...m.message,recovery:{}}}));
ctx.summaryFixture={items:[...clippedCalls,...failedTools,...restoredMessages]};
run('selectRecords([]);projection.items=summaryFixture.items;currentItems=summaryFixture.items;renderOutcomes()');
const outcome=pattern=>ids.get('outcome-strip').children.find(b=>b.textContent.includes(pattern));
const clippedButton=outcome('model truncation');clippedButton.click();
assert.deepEqual(markedRecords,clippedCalls);assert.equal(clippedButton.attrs['aria-pressed'],'true');
assert(summary(body.children[0]).children[0].textContent.includes('3 executions with model truncation'));
assert.equal(content(body.children[0]).querySelectorAll('details').filter(p=>p.dataset.recordKey).length,3);
assert(ids.get('selection-preview').textContent.includes('Selected 3 records'));
assert(content(body.children[0]).querySelectorAll('summary').some(s=>s.children[0]?.textContent.includes('Execution 2')));
clippedButton.click();assert.equal(markedRecords.length,0);assert(ids.get('record-detail').hidden);assert.equal(clippedButton.attrs['aria-pressed'],'false');
outcome('tool failures').click();assert.deepEqual(markedRecords,failedTools);
outcome('recovered deliveries').click();assert.deepEqual(markedRecords,restoredMessages);assert.equal(outcome('tool failures').attrs['aria-pressed'],'false');
console.log('PASS: summary buttons select matching groups, name matching details, show all records, switch groups and toggle off');
