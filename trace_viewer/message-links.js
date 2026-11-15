/* Exact message/context associations. Browser + Node; no DOM dependencies. */
(function(root){
'use strict';
function messageId(e){const d=e.data||{},r=d.receipt||{};return d.message_id||r.messageId||r.id||r.message?.id||null}
function extractMessageLinks(events){const sent=new Map(),links=[],seen=new Set();let ambiguous=0;for(const e of events){if(e.type!=='message.sent')continue;const id=messageId(e);if(!id||!e.channel_id||!e.run_id)continue;const key=JSON.stringify([e.run_id,e.channel_id,id]);if(!sent.has(key))sent.set(key,[]);sent.get(key).push(e)}
 for(const context of events){if(context.type!=='context.prepared'||!context.invocation_id||!context.agent_id)continue;const data=context.data||{},manifest=data.message_slice;if(!manifest||!Array.isArray(manifest.included))continue;
 for(const record of manifest.included){const id=record.message_id;if(!id)continue;const candidates=sent.get(JSON.stringify([context.run_id,context.channel_id,id]))||[];if(candidates.length!==1){if(candidates.length>1)ambiguous++;continue}const message=candidates[0];if(message.agent_id===context.agent_id)continue;if(!message.agent_id&&(message.data?.sender!=='human'))continue;const sentTime=Date.parse(message.occurred_at),contextTime=Date.parse(context.occurred_at);if(!Number.isFinite(sentTime)||!Number.isFinite(contextTime)||sentTime>contextTime)continue;
 const key=JSON.stringify([context.run_id,id,context.invocation_id]);if(seen.has(key))continue;seen.add(key);
 links.push({link_id:'message-context:'+JSON.stringify([context.run_id,context.channel_id,id,context.invocation_id]),type:'message_in_context',certainty:'recorded',
 run_id:context.run_id,channel_id:context.channel_id,message_id:id,
 source_agent_id:message.agent_id||null,source_invocation_id:message.invocation_id||null,
 target_agent_id:context.agent_id,target_invocation_id:context.invocation_id,
 sent_at:message.occurred_at,context_prepared_at:context.occurred_at,
 partial:record.partial===true,source_event_id:message.event_id,context_event_id:context.event_id,
 evidence:{included_record:record,message_slice:manifest,resumed:!!data.resumed},
 semantics:'Message was included in the newly submitted context, not proof of model attention or causal influence.'});
 }}return{schema_version:'maslab-message-links-v1',links,stats:{confirmed:links.length,ambiguous_matches:ambiguous},limitations:['Only exact run/channel/message IDs in context.prepared.message_slice.included are linked.','No inferred causality, inherited dsh memory, file dependencies or guessed message matches.']}}
root.MessageLinks={messageId,extractMessageLinks};if(typeof module!=='undefined')module.exports=root.MessageLinks;
})(typeof globalThis!=='undefined'?globalThis:this);
