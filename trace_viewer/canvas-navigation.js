/* Pure zoom geometry; independent of rendering, importable by Node. */
(function(root){
function anchoredScroll({oldWidth,newWidth,scrollLeft,pointerX,labelWidth=156,rightPadding=20}){const oldSpan=Math.max(1,oldWidth-labelWidth-rightPadding),newSpan=Math.max(1,newWidth-labelWidth-rightPadding);const timeFraction=Math.max(0,Math.min(1,(scrollLeft+pointerX-labelWidth)/oldSpan));return Math.max(0,labelWidth+timeFraction*newSpan-pointerX)}
function clampZoom(z){return Math.max(1,Math.min(32,z))}
root.CanvasNavigation={anchoredScroll,clampZoom};if(typeof module!=='undefined')module.exports=root.CanvasNavigation;
})(typeof globalThis!=='undefined'?globalThis:this);
