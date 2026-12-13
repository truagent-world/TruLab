const assert=require('node:assert/strict'),N=require('./canvas-navigation.js');
assert.equal(N.clampZoom(.1),1);assert.equal(N.clampZoom(100),32);
const oldWidth=1000,newWidth=2000,scrollLeft=200,pointerX=400;
const next=N.anchoredScroll({oldWidth,newWidth,scrollLeft,pointerX});
const before=(scrollLeft+pointerX-156)/(oldWidth-176),after=(next+pointerX-156)/(newWidth-176);
assert(Math.abs(before-after)<1e-12,'zoom must keep the time under the pointer fixed');
assert.equal(N.anchoredScroll({oldWidth:1000,newWidth:1000,scrollLeft:200,pointerX:400}),200);
const fs=require('node:fs'),path=require('node:path');const html=fs.readFileSync(path.join(__dirname,'index.html'),'utf8');assert(!html.includes('id="play"'));assert(!html.includes('id="cursor"'));assert(html.includes('id="fullscreen-canvas"'));
console.log('PASS: zoom bounds, pointer-anchor preservation, identity zoom, replay removed, fullscreen available');

assert(!html.includes('id="view-mode"'),'one timeline needs no mode switch');
assert(html.includes('id="time-pan"'),'compact timeline keeps horizontal navigation');
