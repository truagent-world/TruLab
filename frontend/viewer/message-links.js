/* Message identity and recorded context inclusion; no inferred attention or causality. */
(function(root){
'use strict';
const messageId=e=>e.data?.message_id||e.data?.receipt?.messageId||e.data?.receipt?.id||e.data?.receipt?.message?.id||null;
const scope=e=>e.experiment_id?'experiment:'+e.experiment_id:'run:'+e.run_id;
const key=e=>JSON.stringify([scope(e),e.channel_id,messageId(e)]);
const time=e=>Date.parse(e.occurred_at||e.observed_at);
async function digest(text){
 const cryptoAPI=root.crypto?.subtle?root.crypto:typeof require==='function'?require('node:crypto').webcrypto:null;
 if(!cryptoAPI)return null;
 const bytes=await cryptoAPI.subtle.digest('SHA-256',new TextEncoder().encode(text));
 return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
}
async function extractMessageLinks(events,recoveries=[]){
 const groups=new Map(),links=[],messages=[],seen=new Set();let ambiguous=0,mismatched=0;
 for(const e of events){
  if(!['message.sent','message.received','message.published'].includes(e.type)||!messageId(e)||!e.channel_id)continue;
  const k=key(e);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(e);
 }
 for(const [k,rows]of groups){
  rows.sort((a,b)=>time(a)-time(b));
  const sent=rows.filter(e=>e.type!=='message.received');
  const bodies=[...new Set(rows.map(e=>e.data?.content).filter(v=>typeof v==='string'))];
  const actors=[...new Set(rows.map(e=>e.type==='message.received'?e.data.sender:e.agent_id||e.data.sender).filter(Boolean))];
  const origins=sent.map(e=>({run:e.data.origin?.source_run_id||e.run_id,inv:e.data.origin?.invocation_id||e.invocation_id,agent:e.data.origin?.agent_id||e.agent_id})).filter(o=>o.inv);
  const originKeys=new Set(origins.map(o=>JSON.stringify(o)));
  const uncertain=bodies.length>1||originKeys.size>1||actors.filter(a=>!['human','system'].includes(a)).length>1;
  const first=sent[0]||rows[0],body=bodies.length===1?bodies[0]:null,hash=body===null?null:await digest(body);
  let origin=originKeys.size===1?origins[0]:null,recovery=null;
  for(const rec of recoveries){
   const r=rec.receipt||rec;
   const bound=r.channel_id||r.thread_id;
   if(r.server_message_id!==messageId(first)||bound!==first.channel_id||!hash||r.content_sha256!==hash)continue;
   const saved=events.filter(e=>e.type==='result.saved'&&e.data?.result_id===r.result_id&&e.agent_id===r.agent_id&&e.channel_id===bound&&scope(e)===scope(first));
   if(saved.length!==1||rows.some(e=>e.type==='message.received'&&e.data.sender!==r.agent_id))continue;
   const candidate={run:saved[0].run_id,inv:saved[0].invocation_id,agent:r.agent_id};
   if(!candidate.inv||origin&&JSON.stringify(origin)!==JSON.stringify(candidate))continue;
   origin=candidate;recovery=rec;
  }
  const observed=rows.find(e=>e.type==='message.received');
  const isAgent=!!origin?.agent||!!first.agent_id||observed?.data.sender_type==='agent';
  const agent=origin?.agent||first.agent_id||(isAgent?observed?.data.sender:null);
  const message={key:k,id:messageId(first),channel_id:first.channel_id,scope:scope(first),event:first,events:rows,body,hash,
   sender_agent_id:agent||null,sender_type:isAgent?'agent':first.data.sender_type||observed?.data.sender_type||first.data.sender||'unknown',
   source_run_id:uncertain?null:origin?.run||null,source_invocation_id:uncertain?null:origin?.inv||null,
   start:time(first),sent_at:sent[0]?.occurred_at||null,server_created_at:observed?.data.server_created_at||null,
   seq:first.data.seq||first.data.receipt?.messageSeq||first.data.receipt?.seq||observed?.data.seq,
   status:uncertain?'Version/source conflict':recovery?'Recovered':sent.length?'Sent':'Observed',
   ambiguous:uncertain,recovery,consumers:[]};
  messages.push(message);if(uncertain)ambiguous++;
 }
 const byKey=new Map(messages.map(m=>[m.key,m]));
 const contextHashes=new Map();
 for(const m of messages)if(m.body!==null)contextHashes.set(m.key,await digest(m.body.replace(/^[\s\u001c-\u001f]+|[\s\u001c-\u001f]+$/g,'')));
 for(const context of events){
  if(context.type!=='context.prepared'||!context.invocation_id||!context.agent_id)continue;
  const manifest=context.data?.message_slice;
  if(!Array.isArray(manifest?.included))continue;
  for(const record of manifest.included){
   if(!record.message_id||manifest.dropped_message_ids?.includes(record.message_id))continue;
   const m=byKey.get(JSON.stringify([scope(context),context.channel_id,record.message_id]));
   if(!m||m.ambiguous||m.sender_agent_id===context.agent_id)continue;
   // Controller _text strips surrounding whitespace before policy hashes the body.
   const contextHash=record.revision_semantics==='observed_body_digest'?contextHashes.get(m.key):m.hash;
   if(record.content_sha256&&(!contextHash||record.content_sha256!==contextHash)){mismatched++;continue;}
   // Observation can be later than delivery, but without an earlier recorded publication we cannot order it.
   const publication=Date.parse(m.sent_at||m.server_created_at||m.event.occurred_at||m.event.observed_at);
   if(!Number.isFinite(publication)||publication>time(context))continue;
   const identity=JSON.stringify([m.key,context.run_id,context.invocation_id]);
   if(seen.has(identity))continue;seen.add(identity);
   const link={link_id:'message-context:'+identity,type:'message_in_context',certainty:'recorded',
    run_id:context.run_id,source_run_id:m.source_run_id,target_run_id:context.run_id,channel_id:context.channel_id,
    message_key:m.key,message_id:m.id,source_agent_id:m.sender_agent_id,source_invocation_id:m.source_invocation_id,
    target_agent_id:context.agent_id,target_invocation_id:context.invocation_id,sent_at:m.sent_at,
    context_prepared_at:context.occurred_at,partial:record.partial===true,source_event_id:m.event.event_id,context_event_id:context.event_id,
    evidence:{included_record:record,message_slice:manifest,resumed:!!context.data.resumed},
    semantics:'This message was included in the submitted context; this does not prove model adoption or assign fault.'};
   links.push(link);m.consumers.push(link);
  }
 }
 return{schema_version:'trulab-message-links-v2',messages,links,stats:{confirmed:links.length,ambiguous_matches:ambiguous,body_mismatches:mismatched},
  limitations:['Cross-controller sessions are linked only within the same experiment; legacy logs without an experiment remain isolated by run.','Links require an explicit message ID and context manifest; messages with mismatched body versions are not linked.','Shared files are associated by recorded path only, without verified version transfer or causal dependency.']};
}
root.MessageLinks={messageId,extractMessageLinks,digest};if(typeof module!=='undefined')module.exports=root.MessageLinks;
})(typeof globalThis!=='undefined'?globalThis:this);
