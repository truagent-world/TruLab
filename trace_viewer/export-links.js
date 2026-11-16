#!/usr/bin/env node
/* Usage: node tools/trace_viewer/export-links.js input.json output.json */
'use strict';
const fs=require('node:fs'),path=require('node:path');
const {extractMessageLinks}=require('./message-links.js');
if(process.argv.length!==4){console.error('Usage: node export-links.js input.json|jsonl output.json');process.exit(2)}
const [input,output]=process.argv.slice(2);const text=fs.readFileSync(input,'utf8');let payload;
try{payload=JSON.parse(text)}catch{payload={events:text.split(/\r?\n/).filter(l=>l.trim()).map(l=>JSON.parse(l))}}
if(Array.isArray(payload))payload={events:payload};if(!Array.isArray(payload.events))throw Error('Expected canonical events array');
(async()=>{
const result=await extractMessageLinks(payload.events,payload.recovery_receipts||[]);fs.mkdirSync(path.dirname(output),{recursive:true});
const fd=fs.openSync(output,'w',0o600);fs.writeFileSync(fd,JSON.stringify({...payload,message_links:result},null,2));fs.closeSync(fd);
console.log(JSON.stringify(result.stats));console.log(path.resolve(output));

})().catch(error=>{console.error(error);process.exitCode=1;});
