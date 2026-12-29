<script setup lang="ts">
import { computed,onBeforeUnmount,ref,watch } from 'vue';
import { api } from '../api';
import SubtitleMeters from './SubtitleMeters.vue';
import type { SubtitleState } from '../subtitleProgress';

type Device='cpu'|'cuda'|'auto';
type State=SubtitleState;
type Job={
  id:string;episode_id:string;segment_id?:string|null;source_url:string;assembled?:boolean;status:State;
  progress:number;message:string;stage?:string;scan_seconds?:number;created?:number;requested_device?:Device;device?:'cpu'|'cuda'|'copy';fallback?:string;
  elapsed?:number;result?:{path:string;duration:number;changed_frames:number}|null
};
type Item={episode_id:string;job_id?:string;kind?:'parts'|'export';status:State;message:string};
type Summary={id:string;device:Device;total:number;done:number;active:boolean;created:number};
type Batch=Summary&{items:Item[]};
type ResponseState={jobs:Job[];batches:Summary[];batch:Batch|null;episode_states?:Record<string,State>};
const props=defineProps<{projectId:string}>();
const names:Record<Device,string>={cpu:'CPU',cuda:'GPU',auto:'GPU 优先'};
const statuses:Record<State,string>={PREPARING:'核对成片',QUEUED:'等待中',RUNNING:'处理中',SUCCEEDED:'已保存',NO_SUBTITLES:'未检出字幕',FAILED:'失败',SKIPPED:'已跳过'};
const options:Device[]=['cpu','cuda','auto'];
const device=ref<Device>('cpu');
try{
  const previous=localStorage.getItem('r52-sttn-device') as Device;
  if(options.includes(previous))device.value=previous;
}catch{}
function choose(value:Device){
  if(!options.includes(value))return;
  device.value=value;
  try{localStorage.setItem('r52-sttn-device',value)}catch{}
}
const deviceName=computed(()=>names[device.value]);
const jobs=ref<Job[]>([]),batches=ref<Summary[]>([]),batch=ref<Batch|null>(null);
const batchId=ref(''), service=ref(''), opened=ref(false), submitting=ref(false);
const error=ref(''), compare=ref('');
const busyStates=new Set<State>(['PREPARING','QUEUED','RUNNING']);
const pending=computed(()=>batches.value.some(item=>item.active)||jobs.value.some(j=>busyStates.has(j.status)));
const countByState=computed(()=>{
  const counts=new Map<State,number>();
  for(const item of batch.value?.items||[])counts.set(item.status,(counts.get(item.status)||0)+1);
  return Array.from(counts).map(([k,n])=>statuses[k]+' '+n).join('　');
});
const projectStates=ref<Record<string,State>>({});
const projectSummary=computed(()=>{
  const states=Object.values(projectStates.value);
  if(!states.length)return '';
  const counts:Record<string,number>={};
  for(const state of states){
    const label=busyStates.has(state)?'处理中':statuses[state];
    counts[label]=(counts[label]||0)+1;
  }
  return Object.entries(counts).map(([label,n])=>label+' '+n+' 集').join(' · ');
});
const lastByEpisode=computed(()=>{
  const latest=Object.fromEntries(Object.entries(projectStates.value).map(([eid,status])=>[eid,statuses[status]]));
  for(const item of batch.value?.items||[])if(!(item.episode_id in latest))latest[item.episode_id]=statuses[item.status];
  return latest;
});
const copied=ref('');
const outputFolder=computed(()=>{
  const file=jobs.value.find(x=>x.status==='SUCCEEDED'&&x.result?.path)?.result?.path||'';
  return file.slice(0,Math.max(0,file.lastIndexOf('/'),file.lastIndexOf('\\')));
});
async function copyFolder(){
  try{
    await navigator.clipboard.writeText(outputFolder.value);
    copied.value='已复制目录';
  }catch{copied.value='可选中下方路径手动复制'}
}
watch(outputFolder,()=>{copied.value=''});
const retryIds=computed(()=>batch.value?.items.filter(x=>x.status==='FAILED'||x.status==='SKIPPED').map(x=>x.episode_id)||[]);
const detailById=computed(()=>new Map(jobs.value.map(job=>[job.id,job])));
const list=computed<{item:Item;job?:Job}[]>(()=>batch.value?
  batch.value.items.map(item=>({item,job:detailById.value.get(item.job_id||'')})):
  jobs.value.map(job=>({item:{episode_id:job.episode_id,status:job.status,message:job.message,job_id:job.id},job})));
const hint=computed(()=>device.value==='cuda'?'需兼容的 NVIDIA 显卡和至少 5 GiB 空闲显存。':
  device.value==='auto'?'GPU 不可用或显存不足时改用 CPU。':'');
let followLatest=true;
let epoch=0,timer:ReturnType<typeof setTimeout>|undefined;
const requestIds=new Map<string,string>();
function episodeName(id:string){return id.replace(/^EP0*(\d+)$/,'第 $1 集')}
function label(b:Summary){
  const stamp=new Date(b.created*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  return stamp+' · '+names[b.device]+' · '+b.done+'/'+b.total+' 集';
}
function used(j:Job){
  if(j.device==='copy')return '独立字幕轨 · 直接复制';
  if(j.device==='cuda')return 'STTN · GPU';
  if(j.device==='cpu')return 'STTN · CPU';
  if(j.status==='NO_SUBTITLES')return '仅扫描';
  return names[j.requested_device||'cpu'];
}
function halt(){epoch++;if(timer!==undefined)clearTimeout(timer);timer=undefined;}
function later(wait:number){
  if(timer!==undefined)clearTimeout(timer);
  timer=setTimeout(()=>{timer=undefined;void refresh()},wait);
}
async function address(){
  for(let i=0;i<10;i++){
    const info=await api('/subtitle-service');
    if(info?.url&&/^http:\/\/127\.0\.0\.1:\d{1,5}$/.test(info.url))return String(info.url);
    if(i<9)await new Promise(resolve=>window.setTimeout(resolve,700));
  }
  throw new Error('去字幕服务未就绪，请稍后重试。');
}
async function request<T>(path:string,body?:unknown):Promise<T>{
  service.value=await address();
  let res:Response;
  try{
    res=await fetch(service.value+path,{signal:AbortSignal.timeout(16000),...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
  }catch{throw new Error('无法连接去字幕服务。可查看数据目录下 runtime/r376-subtitle.log。')}
  const value=await res.json().catch(()=>null);
  if(!res.ok||!value)throw new Error(value?.message||'读取去字幕任务失败。');
  return value;
}
async function refresh(){
  const e=epoch;
  if(!props.projectId||submitting.value)return;
  try{
    const path='/jobs?project='+encodeURIComponent(props.projectId);
    const watchId=followLatest&&batch.value&&!batch.value.active?'':batchId.value;
    let state=await request<ResponseState>(path+(watchId?'&batch='+watchId:''));
    if(e!==epoch)return;
    // An active batch can be launched from another tab. Restore the full cohort
    // instead of calculating batch percentages from the last 100 job records.
    if(followLatest){
      const head=state.batches.find(b=>b.active)||state.batches[0];
      if(head&&head.id!==watchId){
        const recent=!state.batch?state.jobs[0]:undefined;
        const view=await request<ResponseState>(path+'&batch='+head.id);
        if(e!==epoch)return;
        const newerSingle=recent&&!head.active&&(recent.created||0)>head.created&&
          !view.batch?.items.some(item=>item.job_id===recent.id);
        if(!newerSingle){state=view;batchId.value=head.id}
        else batchId.value='';
      }
    }
    jobs.value=state.jobs;batches.value=state.batches;batch.value=state.batch;projectStates.value=state.episode_states||{};error.value='';
    later(pending.value?(opened.value?1100:1800):(opened.value?8000:20000));
  }catch(exc){
    if(e!==epoch)return;
    error.value=(exc as Error).message;
    later(opened.value||pending.value?4500:16000);
  }
}
function show(id=batchId.value){
  if(submitting.value)return;
  halt();opened.value=true;compare.value='';batchId.value=id;error.value='';
  if(batch.value?.id!==id){jobs.value=[];batch.value=null}
  void refresh();
}
function close(){opened.value=false;compare.value=''}
function selectBatch(e:Event){followLatest=false;show((e.target as HTMLSelectElement).value)}
function selectDevice(e:Event){choose((e.target as HTMLSelectElement).value as Device)}
async function send(source:string,ids:string[]){
  if(submitting.value||(!source&&!ids.length))return;
  halt();followLatest=false;const e=epoch,pid=props.projectId,mode=device.value;
  const scope=JSON.stringify([pid,mode,ids]);
  opened.value=true;submitting.value=true;error.value='';compare.value='';
  try{
    if(ids.length){
      const rid=requestIds.get(scope)||crypto.randomUUID().replaceAll('-','');
      requestIds.set(scope,rid);
      const answer=await request<Batch>('/batches',{project_id:pid,episode_ids:ids,device:mode,request_id:rid});
      if(e!==epoch)return;
      requestIds.delete(scope);
      batchId.value=answer.id;batch.value=answer;jobs.value=[];
      batches.value=[answer,...batches.value.filter(x=>x.id!==answer.id)];
    }else{
      const answer=await request<Job>('/jobs',{project_id:pid,source_url:source,device:mode});
      if(e!==epoch)return;
      batchId.value='';batch.value=null;
      jobs.value=[answer,...jobs.value.filter(t=>t.id!==answer.id)];
    }
    later(60);
  }catch(exc){if(e===epoch)error.value=(exc as Error).message}
  finally{if(e===epoch)submitting.value=false}
}
function submit(source:string){return send(source,[])}
function submitBatch(ids:string[]){return send('',[...new Set(ids)])}
function resultUrl(job:Job,download=false){return service.value+'/result/'+job.id+(download?'?download=1':'')}
watch(()=>props.projectId,()=>{
  halt();followLatest=true;close();jobs.value=[];batches.value=[];batch.value=null;batchId.value='';error.value='';submitting.value=false;
  projectStates.value={};requestIds.clear();later(350);
},{immediate:true});
onBeforeUnmount(halt);
defineExpose({submit,submitBatch,device,deviceName,choose,submitting,lastByEpisode});
</script>

<template>
  <section class="panel subtitle-entry">
    <div class="panel-head subtitle-tools">
      <h3>视频后处理</h3>
      <div class="actions left">
        <label class="device-control">去字幕设备
          <select :value="device" @change="selectDevice" aria-label="去字幕设备" :disabled="submitting">
            <option v-for="key in options" :value="key" :key="key">{{ names[key] }}</option>
          </select>
        </label>
        <button v-if="!batch && !error" type="button" class="ghost" @click="show()">去字幕任务<span v-if="pending"> · 处理中</span></button>
      </div>
    </div>
    <p v-if="hint" class="subtle">{{ hint }}</p>
    <p v-if="projectSummary" class="project-subtitle-summary" role="status">
      <strong>本项目整集记录 · {{Object.keys(projectStates).length}} 集</strong>
      <span>{{projectSummary}}</span>
    </p>
    <SubtitleMeters :rows="list" :batch="!!batch" :offline="!!error" />
    <button class="ghost batch-summary" type="button" v-if="batch" @click="show()">
      去字幕任务 · {{ batch.done }}/{{ batch.total }} 集　{{ batch.active?countByState:"查看明细 ›" }}
    </button>
    <p v-if="!opened&&error" class="inline-error" role="status">{{ error }} <button type="button" @click="show()">重新连接</button></p>
  </section>
  <Teleport to="body">
    <div v-if="opened" class="subtitle-backdrop" @click.self="close" @keydown.esc.stop="close">
      <section class="subtitle-dialog" role="dialog" aria-modal="true" aria-labelledby="subtitle-title">
        <header>
          <div class="panel-head subtitle-tools">
            <h3 id="subtitle-title">去字幕任务</h3>
            <button type="button" class="ghost" @click="close">关闭</button>
          </div>
          <div class="subtitle-controls">
            <label class="device-control">查看批次
              <select aria-label="查看批次" :value="batchId" :disabled="submitting" @change="selectBatch">
                <option value="">最近任务</option>
                <option v-for="b of batches" :value="b.id" :key="b.id">{{ label(b) }}</option>
              </select>
            </label>
            <label class="device-control">新任务设备
              <select aria-label="新任务设备" :value="device" :disabled="submitting" @change="selectDevice">
                <option v-for="key in options" :value="key" :key="key">{{ names[key] }}</option>
              </select>
            </label>
            <button v-if="!error" type="button" class="ghost" :disabled="submitting" @click="show()">刷新</button>
          </div>
          <p class="subtle">关闭后继续处理，保留原片。</p>
          <div v-if="outputFolder" class="folder-summary">
            <button type="button" class="ghost" @click="copyFolder">{{ copied||'复制保存目录' }}</button>
            <small :title="outputFolder">{{ outputFolder }}</small>
          </div>
          <p v-if="submitting" role="status">正在提交去字幕任务…</p>
          <p v-if="error" class="inline-error" role="alert">{{ error }} <button type="button" class="ghost" @click="show()">重新连接</button></p>
          <SubtitleMeters :rows="list" :batch="!!batch" :offline="!!error" />
          <div v-if="batch" class="subtitle-tally">
            <div class="panel-head subtitle-tools">
              <strong>{{ names[batch.device] }} · 已处理 {{ batch.done }}/{{ batch.total }} 集</strong>
              <button v-if="retryIds.length" type="button" class="ghost" :disabled="submitting||batch.active" @click="submitBatch(retryIds)">重试失败及跳过的 {{ retryIds.length }} 集</button>
            </div>
            <progress :value="batch.done" :max="batch.total" aria-label="本批次已处理集数"/>
            <small v-if="batch.active||batch.total===1" role="status">{{ countByState }}</small>
          </div>
        </header>
        <p v-if="!error&&!list.length&&!submitting">暂无任务。勾选集数后可批量去字幕。</p>
        <article v-for="{item,job} in list" :key="item.job_id||item.episode_id" class="subtitle-job">
          <div class="panel-head subtitle-tools">
            <strong>{{ episodeName(item.episode_id) }} · {{ job?.segment_id || (item.kind==='parts'||job?.assembled?'分段合并':'整集') }}</strong>
            <div class="job-chips"><span v-if="job" class="chip">{{ used(job) }}</span><span class="chip job-state" :data-state="item.status">{{ statuses[item.status] }}</span></div>
          </div>
          <p>{{ item.message }}<span v-if="job?.elapsed!=null"> · {{ Math.round(job.elapsed) }} 秒</span></p>
          <p v-if="job?.fallback" class="device-note">{{ job.fallback }}</p>
          <template v-if="job&&item.status==='SUCCEEDED'&&job.result">
            <div class="actions left">
              <a :href="resultUrl(job,true)" target="_blank" rel="noopener noreferrer">下载副本</a>
              <button v-if="job.result.path.endsWith('.mp4')" type="button" class="ghost" @click="compare=compare===job.id?'':job.id">{{ compare===job.id?'收起预览':job.source_url?'对比原片':'预览副本' }}</button>
            </div>
            <small class="subtitle-path">{{ job.result.path }}</small>
            <div v-if="compare===job.id" class="subtitle-compare">
              <figure v-if="job.source_url"><figcaption>原片</figcaption><video :src="job.source_url" controls preload="metadata" playsinline /></figure>
              <figure><figcaption>去字幕副本</figcaption><video :src="resultUrl(job)" crossorigin="anonymous" controls preload="metadata" playsinline /></figure>
            </div>
          </template>
          <button v-if="item.status==='FAILED'||item.status==='SKIPPED'" type="button" class="ghost" :disabled="submitting" @click="job?.source_url?submit(job.source_url):submitBatch([item.episode_id])">用 {{ deviceName }} 重试</button>
        </article>
      </section>
    </div>
  </Teleport>
</template>
<style scoped>
.subtitle-tools,.subtitle-controls,.device-control,.job-chips{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.subtitle-tools{justify-content:space-between}.device-control{margin:0;font-size:14px;color:#425856;white-space:nowrap}
.device-control select{width:auto;max-width:100%;margin:0;min-height:36px;min-width:108px}
.subtitle-entry p,.subtitle-dialog p{margin:6px 0;font-size:14px;line-height:1.55}
.project-subtitle-summary{display:flex;flex-wrap:wrap;gap:4px 16px;color:#204f43}
.subtitle-entry .batch-summary{margin-top:7px;white-space:normal;text-align:left;font-size:13px;color:#17664c}
.subtitle-backdrop{position:fixed;inset:0;z-index:1600;display:grid;place-items:center;background:#16282888;padding:16px}
.subtitle-dialog{box-sizing:border-box;width:min(820px,96vw);max-height:92vh;overflow:auto;overscroll-behavior:contain;background:#f7faf8;color:#25343c;border-radius:14px;padding:0 22px 18px;box-shadow:0 20px 80px #15292548}
.subtitle-dialog header{position:sticky;top:0;background:#f7faf8;z-index:1;padding:16px 0 10px;border-bottom:1px solid #d7e0db}
.subtitle-dialog h3{margin:0}.subtitle-controls{margin:10px 0}
.folder-summary{display:flex;gap:10px;align-items:center;margin:8px 0}.folder-summary button{flex-shrink:0}.folder-summary small{display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;direction:rtl;text-align:left;color:#455f56;user-select:all}
.subtitle-tally{margin-top:8px;background:#e6f1ed;border-radius:10px;padding:12px 14px;color:#204f43}
.subtitle-dialog progress{display:block;accent-color:#147b60;height:10px;width:100%;margin:8px 0}
.subtitle-job{padding:14px 0;border-bottom:1px solid #d7e0db;overflow-wrap:anywhere}
.job-state[data-state="FAILED"]{color:#992727;background:#ffe4df}
.job-state[data-state="SKIPPED"],.device-note{color:#925900;background:#ffefcd}
.job-state[data-state="SUCCEEDED"]{color:#066742;background:#d5efe3}
.device-note{border-radius:6px;padding:4px 9px}
.subtitle-path{display:block;margin-top:7px;color:#61726a}
.subtitle-compare{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(250px,100%),1fr));gap:12px;margin-top:12px}
.subtitle-compare figure{margin:0}.subtitle-compare video{width:100%;max-height:55vh;background:#202522}
@media(max-width:720px),(max-height:760px){.subtitle-dialog header{position:static}.subtitle-dialog{padding:0 13px 12px;max-height:94vh;width:100%}.device-control{white-space:normal;max-width:100%}.subtitle-backdrop{padding:7px}}
</style>
