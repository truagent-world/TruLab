/* Portions Copyright (c) 2026 DeepSeek. MIT; see DSH-MAZE-LICENSE.
Adapted from lamost423/dsh-maze @ fb83f3076b4683f23672cefd571e63534f5bc166:
verdict.js argTokens/argSimilarity/analyzeFailureChains; maze-upload.html prog.
Recovery here means first later successful execution, not business problem resolution. */
(function(root){
function argTokens(s){
  const out = new Set()
  for (const w of String(s).split(/[^\w\u4e00-\u9fff./-]+/)) if (w.length > 2) out.add(w)
  return out
}

/** Argument similarity: token-set Jaccard, used to identify nearly identical repeated calls. */
function argSimilarity(a, b){
  const ta = argTokens(a), tb = argTokens(b)
  if (ta.size === 0 || tb.size === 0) return 0
  let inter = 0
  for (const w of ta) if (tb.has(w)) inter += 1
  return inter / (ta.size + tb.size - inter)
}


const ANALYSIS_RULES={IDENTICAL_SIMILARITY:0.6,RECOVERY_WINDOW:120};
function analyzeFailureChains(calls){
  const chains = []
  for (let i = 0; i < calls.length; i++){
    if (calls[i].v !== 'error') continue
    const next = calls[i + 1] ?? null
    let mode = 'none'
    if (next !== null){
      if (next.name !== calls[i].name) mode = 'switch'
      else mode = argSimilarity(calls[i].args, next.args) >= ANALYSIS_RULES.IDENTICAL_SIMILARITY ? 'identical' : 'strategy'
    }
    let recoverSec = null
    for (let j = i + 1; j < calls.length; j++){
      if (calls[j].v === 'ok'){ recoverSec = Math.max(0, Math.round((calls[j].s - calls[i].s) * 10) / 10); break }
    }
    chains.push({ i, name: calls[i].name, s: calls[i].s, mode, recoverSec,
      recovered: recoverSec !== null && recoverSec <= ANALYSIS_RULES.RECOVERY_WINDOW })
  }
  return chains
}

function progress(t,s,e){return e-s<=0?(t>=e?1:0):(t-s)/(e-s)}
root.MazeCore={argSimilarity,analyzeFailureChains,progress};
if(typeof module!=='undefined')module.exports=root.MazeCore;
})(typeof globalThis!=='undefined'?globalThis:this);
