export type SubtitleState='PREPARING'|'QUEUED'|'RUNNING'|'SUCCEEDED'|'NO_SUBTITLES'|'FAILED'|'SKIPPED';
export type ProgressJob={
  episode_id:string;segment_id?:string|null;status:SubtitleState;message:string;progress?:number;
  stage?:string;scan_seconds?:number;device?:string;requested_device?:string;fallback?:string
};
export type ProgressRow={item:ProgressJob;job?:ProgressJob};
type Meter={value:number;label:string;kind:string};
const finished=new Set<SubtitleState>(['SUCCEEDED','NO_SUBTITLES']);
const clamp=(n:number)=>Number.isFinite(n)?Math.max(0,Math.min(1,n)):0;
const full=(label='100%'):Meter=>({value:100,label,kind:'done'});
const empty=(label:string,kind='idle'):Meter=>({value:0,label,kind});
const partial=(n:number,error=false):Meter=>{
  const value=Math.min(99,Math.floor(clamp(n)*100+1e-6));
  return {value,label:(error?'中断 · ':'')+value+'%',kind:error?'error':'active'};
};
const count=(done:number,total:number,unit:string):Meter=>({
  value:total?Math.floor(done*100/total):0,label:done+' / '+total+' '+unit,
  kind:done===total?'done':'error'
});
const epLabel=(j:ProgressJob)=>j.episode_id.replace(/^EP0*(\d+)$/,'第 $1 集')+(j.segment_id?' · '+j.segment_id:'');
function single(j:ProgressJob){
  const title=epLabel(j);
  const p=clamp(j.progress??0);
  const error=j.status==='FAILED';
  const device=j.device==='cuda'?'GPU':j.device==='cpu'?'CPU':j.device==='copy'?'移除字幕轨':'';
  const message=j.status==='RUNNING'&&p>=.989?'正在核验副本':j.message;
  const text=(device?device+' · ':'')+message;
  if(j.status==='NO_SUBTITLES')return {title,text:'未检出字幕，保留原片',detect:full(),erase:empty('无需处理')};
  if(j.status==='SUCCEEDED')return {title,text,detect:full(),erase:full()};
  if(j.status==='SKIPPED')return {title,text:j.message,detect:empty('已跳过','error'),erase:empty('未开始')};
  if(j.status==='PREPARING'||j.status==='QUEUED'||(j.stage==='merge'&&p===0&&!error)){
    return {title,text:j.message,detect:empty(j.status==='QUEUED'?'等待中':'准备中'),erase:empty('等待检测')};
  }
  // R52 weights detection at 0–0.30, output at 0.30–0.99, then verifies the file.
  // Locally assembled episodes retain the "merge" stage while OCR is advancing.
  const rendering=j.stage==='render'||j.scan_seconds!=null||p>.30;
  return {title,text,
    detect:rendering||p===.30?full():partial(p/.30,error),
    erase:rendering?partial((p-.30)/.69,error):empty(error?'未开始':'等待检测')};
}
export function summarize(rows:ProgressRow[],batch:boolean){
  const active=rows.find(r=>r.item.status==='RUNNING')||rows.find(r=>r.item.status==='QUEUED')||
    rows.find(r=>r.item.status==='PREPARING');
  const target=active||rows[0];
  if(!target)return {title:'暂无任务',text:'',detect:empty('等待任务'),erase:empty('等待任务')};
  if(active||!batch||rows.length===1)return single(target.job||target.item);
  const saved=rows.filter(r=>r.item.status==='SUCCEEDED').length;
  const clear=rows.filter(r=>r.item.status==='NO_SUBTITLES').length;
  const skipped=rows.filter(r=>r.item.status==='SKIPPED').length;
  const failed=rows.filter(r=>r.item.status==='FAILED').length;
  const scanned=rows.filter(r=>finished.has(r.item.status)||r.job?.scan_seconds!=null||r.job?.stage==='render').length;
  const toFix=scanned-clear;
  const details=['已保存 '+saved+' 集',clear&&'未检出字幕 '+clear+' 集',skipped&&'跳过 '+skipped+' 集',failed&&'失败 '+failed+' 集'];
  return {title:failed||skipped?'批次结束，部分未处理':'批次完成',text:details.filter(Boolean).join(' · '),
    detect:scanned?count(scanned,rows.length,'集'):empty('未完成','error'),
    erase:toFix?count(saved,toFix,'集已保存'):empty(clear===rows.length?'无需处理':'未执行')};
}
