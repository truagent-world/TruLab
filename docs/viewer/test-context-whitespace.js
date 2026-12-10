const assert=require('node:assert/strict');
const {extractMessageLinks,digest}=require('./message-links.js');
(async()=>{
const sent={type:'message.sent',event_id:'s',run_id:'r',experiment_id:'exp',channel_id:'thread',agent_id:'a',invocation_id:'ia',occurred_at:'2026-12-02T00:00:00Z',data:{receipt:{messageId:'m'},content:'  hello\nworld\n'}};
const record={message_id:'m',revision_semantics:'observed_body_digest',content_sha256:await digest('hello\nworld')};
const ctx={type:'context.prepared',event_id:'c',run_id:'r',experiment_id:'exp',channel_id:'thread',agent_id:'b',invocation_id:'ib',occurred_at:'2026-12-02T00:00:01Z',data:{message_slice:{included:[record]}}};
assert.equal((await extractMessageLinks([sent,ctx])).links.length,1);
assert.equal((await extractMessageLinks([{...sent,data:{...sent.data,content:'hello world'}},ctx])).links.length,0,'internal changes remain rejected');
assert.equal((await extractMessageLinks([sent,{...ctx,channel_id:'other'}])).links.length,0,'channel isolation remains enforced');
const fs=require('fs');const path='runs/web_aea76e1cba7547a8/trace/merged.json';
if(fs.existsSync(path)){const g=await extractMessageLinks(JSON.parse(fs.readFileSync(path)).events);const cross=g.links.filter(l=>l.source_agent_id&&l.source_agent_id!==l.target_agent_id);assert.equal(cross.length,8);assert.equal(g.stats.body_mismatches,0);console.log('Real trace: 8 cross-agent context inclusions verified');}
})();
