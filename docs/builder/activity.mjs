const types={'run.started':'运行开始','run.ended':'运行结束','invocation.started':'开始执行','invocation.ended':'本轮执行结束','agent.state_changed':'状态更新','task.state_changed':'任务进展','message.sent':'发送消息','message.received':'收到消息','resource.service_called':'使用数据工具','result.saved':'保存执行结果','operation.failed':'操作失败','message.submit_failed':'消息提交失败'};
export const taskStatus=value=>({done:'已完成',open:'待领取',claimed:'已领取',in_progress:'进行中',review:'待审核',in_review:'审核中',failed:'失败',cancelled:'已取消',blocked:'受阻'}[value]||value||'待更新');
export const visibleActivity=e=>Boolean(types[e.type]);
export function activity(e,agents={}){
 const d=e.data||{},id=e.agent_id||e.actor_id||d.agent_id||d.sender;
 const who=agents[id]?.name||d.agent_name||(d.sender_type==='agent'?d.sender:'')||'系统';
 let body='';
 if(e.type.startsWith('message.'))body=typeof d.content==='string'?d.content:'';
 else if(e.type==='task.state_changed')body=[taskStatus(d.to_status),d.note].filter(Boolean).join(' · ');
 else if(e.type==='resource.service_called')body=[d.op,d.ok===false?'失败':d.ok===true?'成功':'',...(Array.isArray(d.target_keys)?d.target_keys:[])].filter(Boolean).join(' · ');
 else if(e.type==='agent.state_changed')body=({idle:'空闲',running:'执行中',waiting:'等待',stopped:'已停止'}[d.to]||d.to||'');
 else body=d.reason||d.outcome||d.error_code||'';
 const date=new Date(e.occurred_at||e.observed_at);
 body=({controller_exit:'本次运行已结束',no_reply:'本轮结束，未发送新消息',publication_failed:'结果已生成，消息发送失败',send_held:'消息暂缓发送'}[body]||body);
 return {title:types[e.type]||e.type,who,body:typeof body==='string'?body:JSON.stringify(body),time:Number.isNaN(date.valueOf())?'':date.toLocaleTimeString('zh-CN',{hour12:false})};
}
