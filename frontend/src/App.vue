<script setup lang="ts">
import {BUILD_ID} from './build';
import {branding,loadBranding,defaultLogo} from './branding';
onMounted(()=>{void loadBranding().catch(()=>{});});
import {projectTypeLabel} from './projectType';
import { provide, onMounted, onBeforeUnmount, ref } from 'vue';
import { getBootstrap, getTextInterfaces, type WorkbenchBootstrap } from './workbench-api';
import { useFlowSession } from './session';
import { flowKey } from './context';
import Overview from './views/Overview.vue';
import Projects from './views/Projects.vue';
import ProjectAgent from './views/ProjectAgent.vue';
import Production from './views/Production.vue';
import Videos from './views/Videos.vue';
import AutoEdit from './views/AutoEdit.vue';
import {bridge,refreshEditing} from './editing';
onMounted(()=>{void refreshEditing();window.addEventListener('focus',refreshEditing)});
onBeforeUnmount(()=>window.removeEventListener('focus',refreshEditing));
import Admin from './views/Admin.vue';
import Canvas from './views/Canvas.vue';
import Settings from './views/Settings.vue';
import Updates from './views/Updates.vue';
import Library from './views/Library.vue';
import UiIcon from './components/UiIcon.vue';

const workbench=ref<WorkbenchBootstrap|null>(null),domainError=ref(''),textIssue=ref(''),gpuState=ref('checking');
let domainController:AbortController|undefined,domainTimer:ReturnType<typeof setTimeout>|undefined,domainActive=false;
async function refreshWorkbench(){
 if(!domainActive)return;
 domainController?.abort();
 if(domainTimer)clearTimeout(domainTimer);
 const controller=new AbortController();
 domainController=controller;
 const signal=controller.signal, current=()=>domainActive && domainController===controller;
 // A stalled status endpoint must not hold the other indicators or stop subsequent polls.
 const deadline=setTimeout(()=>controller.abort(),45000);
 const health=getBootstrap(signal).then(value=>{
  const valid=value.build_id===BUILD_ID && (!value.worker.available || value.worker.build_id===BUILD_ID);
  if(current()){
   workbench.value=valid?value:null;
   domainError.value=valid?'':'网页与后台版本不一致，请刷新页面。';
   if(!valid || !value.worker.available)session.domainFake.value=null;
  }
  return valid && value.worker.available;
 }).catch(()=>{
  if(current()){
   workbench.value=null;session.domainFake.value=null;
   domainError.value='后台状态读取失败，正在重试。';
  }
  return false;
 });
 const gpu=fetch('/api/workbench/media/local-runtime',{signal}).then(r=>{
  if(!r.ok)throw Error('GPU 状态读取失败。');
  return r.json();
 }).then(value=>{
  if(!current())return;
  gpuState.value=value.state||'unknown';
  window.dispatchEvent(new CustomEvent('r52-gpu-status',{detail:gpuState.value}));
 }).catch(()=>{if(current()){gpuState.value='unknown';window.dispatchEvent(new CustomEvent('r52-gpu-status',{detail:'unknown'}));}});
 const textMode=Promise.all([health,getTextInterfaces(signal)]).then(([ready,{execution}])=>{
  if(!current())return;
  const mode=execution.effective_mode;
  const confirmed=ready && execution.worker_available && execution.mode_confirmed!==false;
  session.domainFake.value=!confirmed?null:mode==='real'?false:mode==='fixture'?true:null;
  textIssue.value=!ready?'':session.domainFake.value===null?'文本执行模式未确认':
   mode==='real' && !execution.configured?'文本接口未配置':'';
 }).catch(()=>{
  if(!current())return;
  session.domainFake.value=null;
  textIssue.value='文本接口状态读取失败，正在重试。';
 });
 try{await Promise.allSettled([health,textMode,gpu]);}
 finally{
  clearTimeout(deadline);
  if(current())domainTimer=setTimeout(refreshWorkbench,8000);
 }
}
function refreshMode(){session.domainFake.value=null;void refreshWorkbench();}
function pendingMode(){session.domainFake.value=null;domainController?.abort();domainController=undefined;if(domainTimer)clearTimeout(domainTimer);}
onMounted(()=>{domainActive=true;window.addEventListener('text-interfaces-changed',refreshMode);window.addEventListener('text-mode-pending',pendingMode);void refreshWorkbench();});
onBeforeUnmount(()=>{domainActive=false;window.removeEventListener('text-interfaces-changed',refreshMode);window.removeEventListener('text-mode-pending',pendingMode);domainController?.abort();if(domainTimer)clearTimeout(domainTimer);});
const session=useFlowSession();provide(flowKey,session);
const {boot,project,initializing,startupFailed,loadInitial,workspaceReady,workspaceError,loadProduction,page,
 anyDirty,busy,notice,error,conflict,dialog,newName,newText,newExportDirectory,newDialogueLanguage,newSourceKind,
 inputMode,newFile,pending,navGroups,navigate,isOffline,guarded,proceedDiscard,chooseProject,refreshCurrent,
 createProject,fileSelected}=session;
const sidebarArtwork='/assets/theme/scene.svg';
const pageComponents:Record<string,any>={'总览':Overview,'项目管理':Projects,'剧本流程':Production,'制作视频':Videos,'自动剪辑':AutoEdit,'任务后台':Admin,'自由画布':Canvas,'设置':Settings,'在线更新':Updates,'资产库':Library};
</script>
<template>
<div class="shell">
 <aside class="sidebar" :class="{'editing-nav':bridge?.show}">
  <div class="brand"><span class="brand-icon"><img :src="branding.logo || defaultLogo" alt=""></span><div><strong style="overflow-wrap:anywhere">{{ branding.name }}</strong></div></div>
  <nav class="side-nav" aria-label="工作台导航"><div v-for="group in navGroups" :key="group.title"><div class="side-label">{{ group.title }}</div><button v-for="name in group.items" :key="name" class="nav" :class="{active:page===name}" :aria-current="page===name ? 'page' : undefined" @click="name==='项目 Agent' ? guarded(()=>navigate(name)) : navigate(name)"><UiIcon :name="name"/><span>{{ name === '项目 Agent' ? '奶娃助手' : name }}</span></button></div></nav>
  <div class="side-landscape" aria-hidden="true"><img :src="sidebarArtwork" alt=""></div>
 </aside>
 <ProjectAgent v-if="page==='项目 Agent'" />
 <main v-else class="main">
  <header class="masthead"><div class="sky-art" aria-hidden="true"><svg viewBox="0 0 1440 70" preserveAspectRatio="none"><path d="M360 70 Q900 -58 1200 42 L1440 0 V70Z" fill="#dbedff"/><path d="M720 70 Q1260 -28 1440 32 V70Z" fill="#bfdbfe"/></svg></div><label class="masthead-project"><span>项目：</span><select :value="project?.id || ''" :disabled="(initializing || busy) && !project" @change="chooseProject(($event.target as HTMLSelectElement).value)"><option v-if="!project && (initializing || busy)" value="">正在读取项目…</option><option v-for="p in boot.projects" :key="p.id" :value="p.id">{{ p.name }} · {{ projectTypeLabel(p) }} · {{ p.episode_count }} 集</option></select></label><button class="service-lights" @click="navigate('设置')" title="查看服务设置"><span><i :class="workbench===null?'yellow':workbench.worker.available?'green':'red'"></i>任务后台 {{ workbench===null?(domainError?'未知':'检测中'):workbench.worker.available?'在线':'离线' }}</span><span><i :class="gpuState==='online'?'green':['checking','starting','waiting','unknown'].includes(gpuState)?'yellow':'red'"></i>GPU {{ gpuState==='online'?'在线':gpuState==='checking'?'检测中':gpuState==='starting'?'启动中':gpuState==='waiting'?'等待中':gpuState==='disabled'?'未启用':gpuState==='unknown'?'未知':'断开' }}</span></button></header>
  <div class="page-heading">
   <div class="page-heading-title">
    <h1>{{ page }}</h1>
    <span v-if="anyDirty" class="dirty">● 有未保存修改</span>
    <span v-if="isOffline" class="chip warn" role="status">文本模拟模式</span>
    <span v-else-if="textIssue && !domainError && workbench?.worker.available && ['剧本流程','资产库'].includes(page)" class="chip warn" role="status">{{ textIssue }}</span>
   </div>
   <div v-if="['总览','项目管理','剧本流程','资产库'].includes(page)||!project" class="page-actions">
    <button v-if="project && !conflict" class="ghost" :disabled="busy" @click="refreshCurrent">刷新项目</button>
    <button v-if="!project || ['总览','项目管理'].includes(page)" class="primary" @click="guarded(()=>{dialog='create'})">＋ 新建项目</button>
   </div>
  </div>
  <div v-if="domainError" class="message error" role="alert">{{ domainError }}</div>
  <div v-if="error" class="message error"><strong>操作未完成：</strong>{{ error }} <button v-if="conflict" class="link" @click="refreshCurrent">刷新项目并重新检查</button><button class="close" @click="error=''">×</button><div v-if="conflict">版本已变化，当前编辑内容仍保留。刷新前请先复制需要保留的内容。</div></div><div v-if="notice" class="message success">{{ notice }}<button class="close" @click="notice=''">×</button></div>
 <div v-if="!project && (initializing || busy) && ['剧本流程','资产库','制作视频'].includes(page)" class="panel empty" role="status">正在读取项目…</div>
 <div v-else-if="!project && startupFailed && ['剧本流程','资产库','制作视频'].includes(page)" class="panel empty" role="alert">项目读取失败。 <button @click="loadInitial">重试</button></div>
 <div v-else-if="page==='剧本流程' && !workspaceReady" class="panel empty" :role="workspaceError?'alert':'status'">
  <template v-if="workspaceError">{{ workspaceError }} <button @click="loadProduction">重试</button></template>
  <template v-else>正在读取本集制作资料…</template>
 </div>
 <KeepAlive v-else><component :is="pageComponents[page]" :key="page" /></KeepAlive>
 </main>
 <div v-if="dialog" class="overlay" @click.self="dialog=''"><div class="modal" role="dialog" aria-modal="true"><template v-if="dialog==='create'"><h2>新建项目</h2><label>项目名称<input v-model="newName" placeholder="输入项目名称"></label><label>项目类型<select v-model="newDialogueLanguage"><option value="zh">国内项目 · 仅中文对白</option><option value="en">海外项目 · 仅英文对白</option></select></label><label>稿件类型<select v-model="newSourceKind"><option value="raw">原始剧本（保留原对白）</option><option value="production_draft">制作稿（自动核对对白语言）</option></select></label><p v-if="newSourceKind==='production_draft'" class="subtle">自动分析生成全剧分镜和提示词，仅处理文本。调用和断线补发可能计费，额度不足时暂停。</p><label>视频导出位置<input v-model="newExportDirectory" placeholder="例如 E:\视频导出\项目名称"></label><div class="tabs"><a v-if="newSourceKind==='production_draft'" :href="'/api/workbench/production-draft-template/'+newDialogueLanguage" download>下载标准制作稿模板</a><button :class="{selected:inputMode==='paste'}" @click="inputMode='paste'">粘贴剧本</button><button :class="{selected:inputMode==='file'}" @click="inputMode='file'">选择文件</button></div><textarea v-if="inputMode==='paste'" v-model="newText" rows="10" placeholder="在此粘贴剧本"></textarea><label v-else>选择 TXT、MD 或 DOCX 文件<input type="file" accept=".txt,.md,.docx" @change="fileSelected"></label><p v-if="error" class="inline-error">{{ error }}</p><div class="actions"><button class="ghost" @click="dialog=''">取消</button><template v-if="newSourceKind==='production_draft'"><button class="ghost" :disabled="busy" @click="createProject(false)">仅导入</button><button class="primary" :disabled="busy" @click="createProject(true)">导入并分析全剧</button></template><button v-else class="primary" :disabled="busy" @click="createProject(false)">创建项目</button></div></template><template v-else><h2>有未保存的修改</h2><p>继续将丢失未保存的修改。</p><div class="actions"><button class="ghost" @click="dialog='';pending=null">返回编辑</button><button @click="proceedDiscard">放弃修改并继续</button></div></template></div></div>
</div>
</template>
<style>
.page-heading-title{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
@media(min-width:601px){
 .sidebar.editing-nav .side-nav{flex:1 0 auto;min-height:max-content;gap:clamp(3px,.8vh,9px)}
 .sidebar.editing-nav .side-nav>div{gap:clamp(1px,.55vh,6px)}
 .sidebar.editing-nav .side-landscape{flex:0 1 auto;min-height:0;overflow:hidden}
 .sidebar.editing-nav .side-landscape img{max-height:100%;object-fit:cover;object-position:center bottom}
}
@media(min-width:601px) and (max-height:790px){
 .sidebar.editing-nav .side-nav .nav{min-height:33px;padding-block:5px}
 .sidebar.editing-nav .side-nav{justify-content:flex-start;gap:6px}
}
</style>
