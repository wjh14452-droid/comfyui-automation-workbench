<script setup lang="ts">
import {computed, onActivated, onBeforeUnmount, onDeactivated, ref, watch} from 'vue';
import {useFlow} from '../context';
import {bridge,refreshEditing,editing,editingPath,editTime,commandLine,type EditList,type EditSource,type EditJob} from '../editing';
const {project,navigate}=useFlow();
const pid=computed(()=>project.value?.id||'');
const inventory=ref<EditList|null>(null),job=ref<EditJob|null>(null);
const include=ref(false),selected=ref<string[]>([]),extra=ref(''),search=ref(''),tab=ref('ready');
const busy=ref(false),sending=ref(false),error=ref(''),notice=ref(''),pollError=ref(''),video=ref(''),videoName=ref(''),confirm=ref(false);
const rows=computed(()=>inventory.value?.episodes||[]);
const clean=computed(()=>rows.value.filter(s=>s.source==='clean'));
const originals=computed(()=>rows.value.filter(s=>s.source==='no_subtitles'));
const ready=(s:EditSource)=>s.source==='clean'||(s.source==='no_subtitles'&&include.value);
const selectable=computed(()=>rows.value.filter(ready));
const marked=computed(()=>new Set(selected.value));
const picks=computed(()=>selectable.value.filter(r=>marked.value.has(r.episode_id)));
const seconds=computed(()=>picks.value.reduce((n,s)=>n+(s.duration||0),0));
const active=computed(()=>!!job.value&&['QUEUED','RUNNING'].includes(job.value.state));
const locked=computed(()=>busy.value||sending.value);
const episode=(id:string)=>id.replace(/^EP0*(\d+)$/,'第 $1 集');
const visible=computed(()=>rows.value.filter(s=>{
 const q=search.value.trim().toUpperCase();
 const match=!q||(/^\d+$/.test(q)?Number(q)===Number(s.episode_id.slice(2)):s.episode_id.includes(q)||episode(s.episode_id).includes(q));
 return match&&(tab.value==='all'||(tab.value==='ready'?ready(s):!ready(s)));
}));
const shown=computed(()=>visible.value.filter(ready));
const allShown=computed(()=>shown.value.length>0&&shown.value.every(r=>marked.value.has(r.episode_id)));
const cli=computed(()=>commandLine('prepare --project '+pid.value+(picks.value.length?' --episodes '+picks.value.map(r=>r.episode_id).join(','):'')+(include.value?' --include-no-subtitles':'')));
const pendingId=ref(''),pendingBody=ref('');
let epoch=0,live=false,timer:number|undefined,controller:AbortController|undefined;
function clear(){epoch++;controller?.abort();if(timer!==undefined)clearTimeout(timer);timer=undefined;busy.value=false;sending.value=false}
function reset(){
 inventory.value=null;job.value=null;selected.value=[];include.value=false;video.value='';extra.value='';error.value='';notice.value='';search.value='';confirm.value=false;pendingId.value='';tab.value='ready';
}
async function status(g=epoch){
 if(!live||!pid.value||g!==epoch)return;
 if(timer!==undefined)clearTimeout(timer);
 try{
  const r=await editing<{job:EditJob|null}>(editingPath(pid.value)+'jobs',undefined,controller?.signal);
  if(live&&g===epoch){job.value=r.job;pollError.value=''}
 }catch(e){if(live&&g===epoch)pollError.value=(e as Error).message}
 if(live&&g===epoch)timer=window.setTimeout(()=>void status(g),active.value?1600:15000);
}
async function load(){
 clear();const g=epoch,id=pid.value;
 error.value='';notice.value='';video.value='';confirm.value=false;
 if(!live||!id)return;
 busy.value=true;controller=new AbortController();
 void refreshEditing();void status(g);
 try{
  const data=await editing<EditList>(editingPath(id)+'sources',undefined,controller.signal);
  if(g!==epoch||!live||pid.value!==id)return;
  const prior=new Map(rows.value.map(s=>[s.episode_id,s.source_id]));
  inventory.value=data;
  selected.value=selectable.value.filter(r=>marked.value.has(r.episode_id)&&prior.get(r.episode_id)===r.source_id).map(r=>r.episode_id);
  if(!selectable.value.length)tab.value='all';
 }catch(e){if(live&&g===epoch)error.value=(e as Error).message}
 finally{if(g===epoch)busy.value=false}
}
onActivated(()=>{live=true;void load()});
onDeactivated(()=>{live=false;clear();video.value='';confirm.value=false});
onBeforeUnmount(()=>{live=false;clear()});
watch(pid,()=>{clear();reset();if(live)void load()});
watch(include,()=>{selected.value=picks.value.map(r=>r.episode_id);confirm.value=false});
watch([selected,extra],()=>{confirm.value=false});
function toggleAll(){
 const ids=new Set(selected.value),remove=allShown.value;
 for(const row of shown.value)remove?ids.delete(row.episode_id):ids.add(row.episode_id);
 selected.value=Array.from(ids);
}
async function copy(text:string){
 try{await navigator.clipboard.writeText(text);notice.value='已复制，可粘贴到当前电脑的 Codex 会话。'}
 catch{error.value='无法访问剪贴板，请选中下方命令手动复制。'}
}
function payload(){
 return {episodes:picks.value.map(r=>r.episode_id),expected:Object.fromEntries(picks.value.map(r=>[r.episode_id,r.source_id])),
         include_original:include.value,skill_sha256:inventory.value?.skill.sha256,request:extra.value.trim()};
}
async function start(){
 if(!confirm.value||locked.value||active.value||!picks.value.length||!bridge.value?.detected)return;
 const g=epoch,id=pid.value,body=payload(),key=JSON.stringify([id,body]);
 if(key!==pendingBody.value||!pendingId.value){pendingBody.value=key;pendingId.value=crypto.randomUUID().replaceAll('-','')}
 sending.value=true;error.value='';notice.value='';confirm.value=false;
 try{
  const j=await editing<EditJob>(editingPath(id)+'jobs',{...body,mode:'codex',request_id:pendingId.value});
  if(g!==epoch)return;
  job.value=j;pendingId.value='';void status(g);
 }catch(e){if(g===epoch){error.value=(e as Error).message;void status(g)}}
 finally{if(g===epoch)sending.value=false}
}
function preview(eid:string,sourceId?:string){
 videoName.value=episode(eid)+(sourceId?' · 待剪片源':' · 剪辑成片');
 const rel=sourceId?'sources/'+eid+'/video?source_id='+sourceId:'jobs/'+job.value?.id+'/'+eid+'/video';
 video.value='/api/workbench/auto-edit/'+editingPath(pid.value)+rel;
}
async function open(){
 if(!job.value)return;
 try{await editing(editingPath(pid.value)+'jobs/'+job.value.id+'/open',{})}catch(e){error.value=(e as Error).message}
}
</script>
<template>
<div class="editing-space">
 <div v-if="!pid" class="panel empty">请先选择一个项目。</div>
 <div v-else-if="bridge&&!bridge.show" class="panel empty">未检测到独立 Codex CLI。<button @click="navigate('设置')">查看接入方式</button></div>
 <template v-else>
  <section class="panel flexbar">
   <div><span class="chip good">{{bridge?.detected?'独立 Codex CLI':'外部 Agent · 命令行'}}</span>
    <h2>{{inventory?.skill.name||'正在读取剪辑 Skill…'}}</h2>
    <p class="subtle">每集导出一个 MP4，保留原片和去字幕副本。</p></div>
   <div class="actions"><button class="ghost" :disabled="locked" @click="load">刷新片源</button><button @click="navigate('设置')">管理剪辑 Skill</button></div>
   <details v-if="inventory" class="wide"><summary>查看使用中的 Skill</summary><pre>{{inventory.skill.content}}</pre></details>
  </section>
  <p v-if="error||pollError" class="inline-error" role="alert">{{error||pollError}}</p>
  <p v-if="notice" class="media-notice" role="status">{{notice}}</p>
  <section v-if="job" class="panel work-status" aria-live="polite">
   <div class="flexbar"><div><strong>{{active?'剪辑中':'最近一次剪辑'}} · {{job.skill_name}}</strong><p>{{job.message}}</p></div>
    <button v-if="job.files.length" @click="open">打开成片目录</button>
   </div>
   <progress v-if="active" :value="job.done" :max="job.total"></progress>
   <p v-if="active" class="subtle">已处理 {{job.done}} / {{job.total}} 集 · 离开此页后后台继续执行</p>
   <details v-if="job.files.length"><summary>查看剪辑成片 · {{job.files.length}} 集</summary>
    <p class="subtle">{{job.directory}}</p>
    <div v-for="file in job.files" :key="file.episode_id" class="file-row">
     <div><strong>{{file.filename}} · {{editTime(file.duration)}}</strong>
      <p class="subtle">{{file.unchanged?'全长保留':file.clips+' 个区间'}} · {{file.note}}</p></div>
     <button class="ghost" @click="preview(file.episode_id)">预览成片</button>
    </div>
   </details>
   <p v-for="(issue,id) in job.issues" :key="id" class="inline-error">{{episode(String(id))}} · {{issue}}</p>
  </section>
  <div class="edit-grid">
   <section class="panel selection">
    <div class="flexbar"><h3>选择成片</h3><button class="ghost" @click="navigate('制作视频')">前往去字幕</button></div>
    <div class="stats">
     <div><strong>{{clean.length}}</strong><span>去字幕副本</span></div>
     <div><strong>{{originals.length}}</strong><span>未检出字幕</span></div>
     <div><strong>{{rows.length-clean.length-originals.length}}</strong><span>暂无可用片源</span></div>
    </div>
    <label class="check"><input type="checkbox" v-model="include" :disabled="locked"> 包含已检测且未检出字幕的原片</label>
    <div class="filters"><select aria-label="片源筛选" v-model="tab"><option value="ready">当前可选</option><option value="all">全部集数</option><option value="unavailable">当前不可选</option></select>
     <input type="search" placeholder="集号，如 15" aria-label="搜索集号" v-model="search">
     <button class="ghost" @click="toggleAll" :disabled="locked||!shown.length">{{allShown?'取消全选':'全选当前'}} · {{shown.length}}</button>
     <button class="link" @click="selected=[]" :disabled="!selected.length">清空</button>
    </div>
    <p v-if="busy" role="status" class="empty">正在按最新选片核对去字幕记录…</p>
    <p v-else-if="!visible.length" class="empty">没有匹配的集数，请检查筛选或去字幕进度。</p>
    <div v-else class="source-list">
     <div v-for="s in visible" :key="s.episode_id" class="source" :class="{chosen:marked.has(s.episode_id),off:!ready(s)}">
      <label class="check"><input type="checkbox" :value="s.episode_id" v-model="selected" :disabled="!ready(s)||locked">
       <strong>{{episode(s.episode_id)}}</strong><span :class="s.source==='clean'?'clean':'subtle'">{{s.label}}</span>
      </label>
      <span class="seconds">{{s.duration?editTime(s.duration):'—'}}</span>
      <button :title="s.path" class="ghost" :disabled="!ready(s)||!s.source_id" @click="preview(s.episode_id,s.source_id)">预览</button>
     </div>
    </div>
   </section>
   <div class="edit-right">
    <section class="panel summary">
     <h3>本次剪辑</h3><p class="numbers">{{picks.length}} 集 · {{editTime(seconds)}}</p>
     <p class="selected-ids">{{picks.length?picks.map(s=>episode(s.episode_id)).join('、'):'请从左侧勾选成片'}}</p>
     <label>补充要求（可选）<textarea v-model="extra" rows="4" maxlength="4000" placeholder="例如保留前 3 秒，缩短片尾黑场。"></textarea></label>
     <p class="subtle">将保存到</p><p class="path">{{inventory?.directory||'项目导出位置下的自动剪辑目录'}}</p>
     <template v-if="bridge?.detected">
      <button v-if="!confirm" class="primary wide" :disabled="!picks.length||active||locked" @click="confirm=true">{{sending?'正在提交…':active?'当前项目正在剪辑':'开始自动剪辑'}}</button>
      <div v-else class="approve">
       <p>将调用本机 Codex 处理 {{picks.length}} 集，按账号规则消耗额度。剪辑要求、片源路径和检测信息会提供给该 Agent。视频由本地 FFmpeg 输出。</p>
       <div class="actions"><button class="ghost" @click="confirm=false">返回</button><button class="primary" :disabled="locked||active" @click="start">确认调用 Codex</button></div>
      </div>
     </template>
    </section>
    <section class="panel command">
     <h3>用已有 Agent 接手</h3>
     <p class="subtle">将命令交给本机 Agent，即可读取片源和当前 Skill。</p>
     <code>{{cli}}</code>
     <button class="ghost wide" :disabled="!picks.length||locked" @click="copy(cli)">复制所选集数的 CLI 命令</button>
     <button class="link wide" :disabled="!picks.length||locked" @click="copy('请使用下面的 PowerShell 命令获取我在comfyui自动化工作台选择的成片和当前剪辑 Skill。保存为新的 JSON 清单，按 Skill 编写逐集时间表，再用同一 CLI 的 render --manifest 清单路径 --plan 时间表路径 --wait 命令剪辑并核验成片。保留原文件，不重复启动 Codex。'+(extra.trim()?'本次补充要求为 '+extra.trim():'')+'\n'+cli)">复制完整交接要求</button>
    </section>
   </div>
  </div>
 </template>
 <Teleport to="body">
  <div v-if="video" class="edit-overlay" role="dialog" aria-modal="true" :aria-label="videoName" @click.self="video=''" @keydown.esc="video=''">
   <div class="player"><div class="flexbar"><strong>{{videoName}}</strong><button @click="video=''">关闭</button></div>
    <video :key="video" controls preload="metadata" playsinline :src="video"></video>
   </div>
  </div>
 </Teleport>
</div>
</template>
<style scoped>
.editing-space{overflow-wrap:anywhere;min-width:0}
.editing-space .panel{margin:0 0 14px;padding:18px}
.flexbar,.file-row,.source,.filters,.check{display:flex;align-items:center;gap:10px}
.flexbar,.file-row{justify-content:space-between;flex-wrap:wrap}
.editing-space h2{font-size:19px;margin:9px 0 4px}
.editing-space h3{font-size:16px;margin:2px 0}
.editing-space details{margin:0;padding:0;background:none;border:0}
.editing-space details summary{padding:3px 0;min-height:0}
.editing-space .work-status{padding-block:12px}
.editing-space .work-status details{margin-top:4px}
.editing-space .flexbar>.actions{margin:0}
.editing-space p{line-height:1.55;margin:6px 0}
.edit-grid{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(280px,1fr);gap:14px;align-items:start}
.edit-grid>*{min-width:0}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:16px 0}
.stats div{background:#e9efec;padding:12px;border-radius:10px;display:flex;flex-direction:column;gap:5px;color:var(--muted);font-size:13px}
.stats div:first-child{background:#dff0e8;color:#216452}
.stats strong,.numbers{font-size:21px;font-variant-numeric:tabular-nums;font-weight:650}
.check{font-weight:400;margin:0;cursor:pointer;flex-wrap:wrap}
.check input{width:16px;height:16px;min-height:16px;margin:0;accent-color:#236553}
.filters{flex-wrap:wrap;padding:12px 0;border-bottom:1px solid var(--line)}
.filters select,.filters input{width:auto;min-width:0;margin:0}
.filters input{flex:1 1 110px;width:110px}
.source-list{max-height:54vh;overflow:auto}
.source,.file-row{padding:9px 6px;border-bottom:1px solid #d4deda}
.source.chosen{background:#e6f3ed}.source.off{opacity:.72}
.source .check{flex:1;min-width:0;font-size:13px}
.source strong{min-width:66px;font-size:14px}
.source button,.file-row button{min-height:30px;padding:6px 10px;font-size:13px}
.clean{color:#18624c}.seconds{font-size:13px;font-variant-numeric:tabular-nums}
.selected-ids{max-height:100px;overflow:auto;color:var(--muted)}
.summary label{display:block;margin:14px 0;font-weight:600}
.summary textarea{display:block;width:100%;margin-top:6px;line-height:1.55;font-weight:400}
.path,.command code,.edit-config code{font-size:12px;line-height:1.55;overflow-wrap:anywhere}
.command code{display:block;margin:12px 0;background:#e6ece9;border-radius:7px;padding:10px;white-space:pre-wrap}
.wide,.work-status progress{width:100%}.summary .primary{margin-top:10px}
.approve{background:#fff4df;padding:12px;border-radius:10px;margin-top:12px}
.editing-space pre{white-space:pre-wrap;max-height:240px;overflow:auto;line-height:1.65}
.edit-overlay{position:fixed;inset:0;background:#17292099;z-index:600;display:grid;place-items:center;padding:16px}
.player{max-width:88vw;min-width:min(360px,88vw);background:#f6f9f7;padding:14px;border-radius:12px}
.player video{max-height:74vh;max-width:82vw;background:#161f1e;display:block;margin:12px auto 0}
@media(max-width:1080px){.edit-grid{grid-template-columns:1fr}.source-list{max-height:390px}}
</style>
