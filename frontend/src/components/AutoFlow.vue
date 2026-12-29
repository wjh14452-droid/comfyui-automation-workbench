<script setup lang="ts">
import {computed, ref, watch, onUnmounted} from 'vue';
import DraftTaskProgress from './DraftTaskProgress.vue';
import { displayId } from '../display-id';
import {useFlow} from '../context';
import {startAutoFlow, getAutoFlow, getCurrentAutoFlow, resumeAutoFlow, splitCatalogRestart, setQueue, grantExpansionRetries, type ExpansionRetryOption, type AutoFlow} from '../workbench-api';
import {getMediaSettings} from '../media-api';
import {mediaReadiness} from '../media-readiness';
import {autoFlowCompletion,autoFlowPollDelay,needsPromptCompletion,episodeJobStatus} from '../auto-flow-status';
const {agent, project, anyDirty, navigate, syncWorkspace, isOffline, domainFake} = useFlow();
const flow=ref<AutoFlow|null>(null), loading=ref(false), reading=ref(false), error=ref('');
const completion=computed(()=>autoFlowCompletion(flow.value,project.value?.draft));
const textTotals=computed(()=>completion.value?.kind==='text'?flow.value?.text_totals:undefined);
const recoveryLabels:Record<string,string>={
 reconnect:'重新连接',correct:'按错误修正',shot_patch:'局部分镜修正',prompt_patch:'补齐提示词',
 scheduled_shots:'按原文锁定对白和切点',keyed_prompts:'按镜号补写提示词',field_patch:'逐项校对',
 receipt_replay:'重新解析原回执',timed_script:'按原稿排镜',review_scene:'复核场次',
 segment_pages:'分段交付',unit_ledger:'逐项生成',continue_segments:'接续下一批',single_segment:'单段生成',
 retry_segments:'重试未完成段',resume_account:'从暂停处继续',
 scene_choices:'按原文选项补缺',single_scene:'单场核对',split_batch:'缩小批次',stream:'流式接收',single_response:'整份接收',
};
const recoverySummary=computed(()=>{
 const flowState=flow.value;
 if(flowState?.run_policy!=='continuous_text_v1')return '';
 const items=Object.entries(flowState.automatic_recoveries||{}).filter(([,count])=>count>0);
 const switches=flowState.strategy_switches||[];
 const last=switches[switches.length-1];
 const label=(method:string)=>recoveryLabels[method]||'调整请求方式';
 const parts=items.map(([method,n])=>label(method)+' '+n+' 次');
 if(last)parts.push('请求调整 '+switches.length+' 次，最近一次'+(last.episode_id?'在 '+last.episode_id+' ':'')+'改用'+label(last.strategy));
 return parts.join(' · ');
});
const pendingCatalogRetry=ref<string|null>(null);
const pendingRetry=ref<{job_id:string;episode_id:string}|null>(null);
const mediaNotices=ref<string[]>([]);
let mediaCheck=0;
async function checkMedia(){
 const check=++mediaCheck;
 mediaNotices.value=[];
 if(domainFake.value===null || !project.value)return;
 try{
  const data=await getMediaSettings();
  if(check===mediaCheck)mediaNotices.value=mediaReadiness(data,isOffline.value);
 }catch{if(check===mediaCheck)mediaNotices.value=['图片和视频接口状态读取失败。'];}
}
let timer:ReturnType<typeof setTimeout>|undefined, generation=0, refreshSequence=0;
function clearPoll(){if(timer)clearTimeout(timer);timer=undefined;}
function stop(){pendingCatalogRetry.value=null;pendingRetry.value=null;clearPoll();generation++;}
function showFlow(result:AutoFlow|null){
 clearPoll();flow.value=result;error.value='';
 if(!result)return;
 const savedVersion=result.project_version??result.version;
 if(savedVersion>(project.value?.version||0) && !anyDirty.value)void syncWorkspace(savedVersion);
 const delay=autoFlowPollDelay(result);
 if(delay!==null)timer=setTimeout(refresh,delay);
}
async function refresh(){
 clearPoll();
 const id=flow.value?.id, pid=project.value?.id, g=generation, read=++refreshSequence;
 if(!pid)return;
 const latest=()=>g===generation && read===refreshSequence && project.value?.id===pid && flow.value?.id===id;
 try{
  const result=id && !completion.value ? await getAutoFlow(id) : await getCurrentAutoFlow(pid);
  if(latest())showFlow(result);
 }catch(e:any){
  if(!latest())return;
  error.value=e.message||'读取自动流程失败';
  if(autoFlowPollDelay(flow.value)!==null)timer=setTimeout(refresh,5000);
 }
}
async function start(){
 const p=project.value;if(!p || loading.value)return;
 stop();const g=generation;loading.value=true;error.value='';
 try{
  const result=await startAutoFlow(p.id,p.version);
  if(g===generation && project.value?.id===p.id)showFlow(result);
 }catch(e:any){if(g===generation)error.value=e.message||'启动失败';}
 finally{if(g===generation)loading.value=false;}
}
watch(()=>project.value?.id,async()=>{
 stop();flow.value=null;error.value='';reading.value=false;
 if(!project.value?.id){loading.value=false;return;}
 const g=generation;loading.value=true;reading.value=true;
 try{await refresh();}finally{if(g===generation){loading.value=false;reading.value=false;}}
},{immediate:true});
async function resume(retryFailed=false){const p=project.value,f=flow.value;if(!p||!f||loading.value)return;loading.value=true;error.value='';try{const result=await resumeAutoFlow(f.id,p.version,retryFailed);if(project.value?.id!==p.id)return;flow.value=result;void refresh();}catch(e:any){error.value=e.message||'恢复失败';}finally{loading.value=false;}}
const addedAttempts=ref<Record<string,number>>({});
async function grantAttempts(option:ExpansionRetryOption){
 const p=project.value,f=flow.value,count=addedAttempts.value[option.episode_id]??1;
 if(!p||!f||loading.value||anyDirty.value)return;
 if(!Number.isSafeInteger(count)||count<1){error.value='请输入正整数次数。';return;}
 loading.value=true;error.value='';
 try{
  const updated=await grantExpansionRetries(f.id,p.version,option,count);
  if(project.value?.id!==p.id||flow.value?.id!==f.id)return;
  flow.value=updated;delete addedAttempts.value[option.episode_id];void refresh();
 }catch(e:any){error.value=e.message||'增加次数失败，请刷新状态。';}
 finally{loading.value=false;}
}
async function releaseHeld(){const p=project.value;if(!p||loading.value)return;loading.value=true;error.value='';try{await setQueue(false,p.id);await refresh();}catch(e:any){error.value=e.message||'恢复项目队列失败';}finally{loading.value=false;}}
async function confirmUnknown(job:{job_id:string;episode_id:string}){const p=project.value,f=flow.value;if(!p||!f||loading.value||anyDirty.value||f.status!=='PAUSED'||!f.unknown_retry_pending_jobs?.some(item=>item.job_id===job.job_id))return;loading.value=true;error.value='';try{const result=await resumeAutoFlow(f.id,p.version,false,job.job_id);if(project.value?.id!==p.id||flow.value?.id!==f.id)return;flow.value=result;void refresh();}catch(e:any){error.value=e.message||'确认失败';}finally{loading.value=false;}}
async function confirmCatalogRetry(){
 const p=project.value,f=flow.value;
 if(!p||!f?.job_id||!f.catalog_retry_action||pendingCatalogRetry.value!==f.job_id||loading.value||anyDirty.value)return;
 loading.value=true;error.value='';
 try{
  const result=await (f.catalog_retry_action==='split' ? splitCatalogRestart(f.id,p.version,f.job_id)
   : resumeAutoFlow(f.id,p.version,false,f.job_id));
  if(project.value?.id!==p.id||flow.value?.id!==f.id)return;
  pendingCatalogRetry.value=null;flow.value=result;void refresh();
 }catch(e:any){error.value=e.message||'目录未能继续';}finally{loading.value=false;}
}
onUnmounted(stop);
watch(()=>[project.value?.id,domainFake.value],()=>{void checkMedia();},{immediate:true});
function activeMedia(f:AutoFlow){const labels:Record<string,string>={image:'图片生成',video:'视频生成',export:'整集导出',poll:'媒体结果查询'};return Object.entries(f.active_media||{}).flatMap(([kind,counts])=>[counts.running ? `${labels[kind] || kind}运行中 ${counts.running} 项` : '',counts.queued ? `${labels[kind] || kind}排队中 ${counts.queued} 项` : ''].filter(Boolean)).join('、');}
function repairable(f:AutoFlow){
 return !!agent.endpoint.value && (f.job_worker_disconnected ||
  (f.status==='PAUSED' && !!(f.error || f.job_error)));
}
async function handToAgent(f:AutoFlow){
 const p=project.value;
 if(!p || p.id!==f.project_id || loading.value || anyDirty.value)return;
 loading.value=true;error.value='';
 try {
  await agent.repair(p.id,p.version,{flow_id:f.id,job_id:f.job_id || undefined});
  if(project.value?.id===p.id)navigate('项目 Agent');
 } catch(e:any) { if(project.value?.id===p.id)error.value=e.message || '这条故障未能交给 Agent。'; }
 finally {loading.value=false;}
}
const stages:Record<string,string>={draft:'整理制作稿',plan:'资产规划',asset_prompts:'图片提示词',storyboard:'逐集分镜计划',video_prompts:'展开视频提示词',images:'图片生成与审核',video:'视频生成',export:'整集导出',poll:'媒体结果查询',done:'完成'};
const statuses:Record<string,string>={ACTIVE:'进行中',PAUSED:'已暂停',REVIEW:'等待处理',COMPLETED:'已完成',读取中:'读取中'};
</script>
<template>
<section class="panel auto-flow" :class="{complete:completion}">
 <div class="panel-head">
  <div><h3>自动生产</h3></div>
  <span v-if="completion" class="chip good" role="status">{{ completion.label }}</span>
  <span v-else-if="flow" class="chip">{{ flow.job_worker_disconnected ? '后台已断开，结果待确认' : flow.queue_paused ? '项目已暂停' : flow.worker_held ? '等待恢复项目队列' : flow.status==='ACTIVE' && flow.worker_available===false ? '后台未运行，等待恢复' : (flow.status==='REVIEW'?'图片待审核':statuses[flow.status] || flow.status) }}</span>
 </div>
 <details v-if="recoverySummary || textTotals" class="flow-log">
   <summary>执行记录</summary>
   <p v-if="textTotals">上次完成 · {{ textTotals.episodes }} 集 · {{ textTotals.scenes }} 场 · {{ textTotals.assets }} 项资产 · {{ textTotals.asset_prompts }} 份图片提示词 · {{ textTotals.storyboards }} 集分镜 · {{ textTotals.video_prompts }} 段视频提示词</p>
   <p v-if="recoverySummary" class="subtle">{{ recoverySummary }}</p>
  </details>
 <template v-if="!completion && !loading && flow?.run_policy!=='continuous_text_v1'">
  <p v-for="message in mediaNotices" :key="message" class="subtle">{{ message }} <button class="link" @click="navigate('设置')">查看设置</button></p>
 </template>
 <p v-if="reading" role="status">正在读取流程进度…</p>
 <div v-else-if="!flow" class="actions left">
  <button v-if="error" class="ghost" :disabled="loading" @click="refresh">刷新状态</button>
  <button class="primary" :disabled="loading || !!error || anyDirty" @click="start()">{{ loading?'启动中…':'开始自动生产' }}</button>
 </div>
 <template v-else-if="completion">
  <p v-if="(completion.kind==='text' || completion.kind==='legacy') && completion.historical" class="subtle">制作稿已变更，当前版本待分析。</p>
  <div class="actions left">
   <button v-if="error || completion.kind==='legacy'" class="ghost" :disabled="loading" @click="refresh">刷新状态</button>
   <button v-if="completion.kind!=='legacy'" class="ghost" :disabled="loading || anyDirty" @click="start()">{{ loading?'启动中…':'重新启动自动生产' }}</button>
  </div>
 </template>
 <template v-else>
  <DraftTaskProgress v-if="flow.draft_progress && !flow.draft_progress.complete" :progress="flow.draft_progress" :paused="flow.queue_paused || flow.status==='PAUSED'" />
  <p v-if="flow.dialogue_localization?.total && flow.stage==='plan'" aria-live="polite">{{ flow.dialogue_localization.target==='en'?'英文':'中文' }}对白 {{ flow.dialogue_localization.completed }} / {{ flow.dialogue_localization.total }} 条</p>
  <p v-if="flow.episode_progress && ['storyboard','video_prompts'].includes(flow.stage)" aria-live="polite">分镜 {{ flow.episode_progress.storyboards }} / {{ flow.episode_progress.episodes }} 集 · 视频提示词 {{ flow.episode_progress.prompt_episodes }} / {{ flow.episode_progress.episodes }} 集，共 {{ flow.episode_progress.prompt_segments }} 段</p>
  <p v-else>当前阶段 · {{ flow.stage==='plan' && flow.plan_phase==='relationships' ? '建立场次关系' : (stages[flow.stage] || flow.stage || '读取中') }}<span v-if="['storyboard','video_prompts'].includes(flow.stage)"> · 已保存 {{ flow.index }}<template v-if="flow.episode_count"> / {{ flow.episode_count }}</template> 集</span></p>
  <p v-if="activeMedia(flow)">媒体队列 · {{ activeMedia(flow) }}</p><p v-if="flow.status==='ACTIVE' && flow.stage==='asset_prompts' && flow.auto_prompt_recoveries" class="subtle">正在补齐资产提示词。</p><p v-if="flow.status==='ACTIVE' && flow.stage==='video_prompts' && Object.values(flow.auto_expansion_repairs||{}).some(n=>n>0)" class="subtle">正在补齐视频提示词。</p><p v-if="!flow.account_hold && flow.service_retry_deadlines && Object.keys(flow.service_retry_deadlines).length" class="subtle">连接暂时中断，后台将自动接续。已发送的请求可能产生费用。</p><div v-if="flow.episode_jobs?.length" class="subtle"><span v-for="job in flow.episode_jobs" :key="job.job_id" :title="job.job_id">{{ job.episode_id }} {{ job.kind==='video_prompts'?'视频提示词':job.kind==='storyboard'?'分镜':'' }} · {{ episodeJobStatus(job.status,job.stage) }}　</span></div><div v-if="flow.status==='PAUSED' && !flow.account_hold && flow.unknown_retry_pending_jobs?.length"><p class="inline-error">原请求结果未决，可能已计费，不会自动重发。请逐项核对后决定是否允许重新发送。</p><button v-for="job in flow.unknown_retry_pending_jobs" :key="job.job_id" class="ghost" :disabled="loading || anyDirty" @click="pendingRetry=job">确认允许重发 {{ job.episode_id }}</button></div><div v-if="flow.catalog_retry_action && flow.job_id">
   <button v-if="pendingCatalogRetry!==flow.job_id" class="ghost" :disabled="loading || anyDirty" @click="pendingCatalogRetry=flow.job_id">{{ flow.catalog_retry_action==='split'?'分批重跑资产目录':'重试当前资产批次' }}</button>
   <div v-else class="actions left"><p>原请求可能已计费，确认后会发起新的请求。</p><button :disabled="loading || anyDirty" @click="confirmCatalogRetry">确认继续</button><button class="ghost" @click="pendingCatalogRetry=null">取消</button></div>
  </div><p v-if="flow.job_id && (flow.status==='PAUSED'||flow.job_worker_disconnected)" :title="flow.job_id">任务 {{ displayId(flow.job_id) }}</p><p v-if="flow.job_worker_disconnected" class="inline-error">后台已断开，原请求可能已发送；请在任务后台核对回执，不会自动重发。</p><p v-if="flow.status==='PAUSED' && flow.job_status==='FAILED'" class="inline-error">当前任务失败：{{ flow.job_error || '请查看任务后台' }}</p><div v-for="option in flow.expansion_retry_options" :key="option.episode_id" class="editor-box">
   <strong>{{ option.episode_id }} 待补 {{ option.missing_segment_ids.length }} 段</strong>
   <p>{{ option.missing_segment_ids.join('、') }} · 已用 {{ option.used }} / {{ option.limit }} 次补缺</p>
   <label>增加次数 <input type="number" min="1" step="1" :value="addedAttempts[option.episode_id]??1" @input="addedAttempts[option.episode_id]=($event.target as HTMLInputElement).valueAsNumber" style="width:5rem"></label>
   <button :disabled="loading || anyDirty" @click="grantAttempts(option)">增加本集补缺次数（可能收费）</button>
   <p class="subtle">仅为缺段调用模型。</p>
  </div><p v-if="flow.error && !flow.expansion_budget_pause" class="inline-error">{{ flow.error }}</p><div class="actions left"><button v-if="error || flow.status==='PAUSED'" class="ghost" :disabled="loading" @click="refresh">刷新状态</button><button v-if="flow.worker_held" :disabled="loading || anyDirty" @click="releaseHeld">恢复项目队列</button><button v-if="flow.status==='REVIEW'" class="ghost" @click="navigate('资产库')">前往资产库</button><button v-if="!flow.account_hold && repairable(flow)" :disabled="loading || anyDirty" @click="handToAgent(flow)">交给 Agent 处理</button><button v-if="flow.status==='PAUSED'" class="ghost" @click="navigate('任务后台')">查看任务</button><button v-if="flow.status==='PAUSED' && flow.account_hold" :disabled="loading || anyDirty" @click="resume(true)">{{ flow.account_hold.category==='quota_exhausted'?'额度恢复后继续（可能收费）':'权限恢复后继续（可能收费）' }}</button><button v-else-if="flow.status==='PAUSED' && (!flow.expansion_budget_pause || flow.expansion_can_continue_others)" :disabled="loading || anyDirty" @click="resume(false)">{{ flow.expansion_budget_pause?'继续其余可运行集':flow.job_status==='UNKNOWN' && (flow.stage==='plan' || flow.stage==='asset_prompts')?'核对回执并继续':'恢复流程' }}</button><button v-if="!flow.account_hold && needsPromptCompletion(flow)" :disabled="loading || anyDirty" @click="resume(true)">补齐未完成提示词（可能收费）</button><button v-else-if="flow.status==='PAUSED' && !flow.account_hold && (flow.job_status==='FAILED' || flow.episode_jobs?.some(job=>job.status==='FAILED'))" :disabled="loading || anyDirty" @click="resume(true)">重新生成失败任务（可能收费）</button></div></template><p v-if="error" class="inline-error">{{ error }}</p><Teleport to="body"><div v-if="pendingRetry && !completion" class="overlay" @click.self="pendingRetry=null"><div class="modal" role="alertdialog" aria-modal="true" aria-labelledby="retry-title"><h2 id="retry-title">确认重新发送</h2><p>{{ pendingRetry.episode_id }} 的原请求结果未决，重新发送可能重复计费。</p><div class="actions"><button class="ghost" :disabled="loading" @click="pendingRetry=null">取消</button><button class="primary" :disabled="loading" @click="confirmUnknown(pendingRetry);pendingRetry=null">确认重发</button></div></div></div></Teleport></section></template>

<style scoped>
.auto-flow.complete{display:flex;align-items:center;flex-wrap:wrap;gap:8px 18px;padding:14px 16px}
.complete .panel-head,.complete .actions,.complete .flow-log{margin:0}
.complete .panel-head{align-items:center;flex-direction:row;flex-wrap:wrap}
.complete .actions{margin-left:auto}
.flow-log summary{font-size:13px;color:#466794}
.flow-log[open]{order:3;flex:1 0 100%;min-width:0}
</style>
