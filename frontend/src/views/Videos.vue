<script setup lang="ts">
import {computed,nextTick,onActivated,onDeactivated,onBeforeUnmount,ref,watch} from 'vue';
import {api} from '../api';
import {useFlow} from '../context';
import {groupIssues} from '../video-issues';
import {orderBySegments} from '../video-order';
import ExportVariantPicker from '../components/ExportVariantPicker.vue';
import ProjectVideoProgress from '../components/ProjectVideoProgress.vue';
import SubtitlePostprocess from '../components/SubtitlePostprocess.vue';
const subtitlePanel=ref<InstanceType<typeof SubtitlePostprocess>|null>(null);
function changeSubDevice(event:Event){
  const value=(event.target as HTMLSelectElement).value;
  if(value==='cpu'||value==='cuda'||value==='auto')subtitlePanel.value?.choose(value);
}

import {remainingEpisodeSegments} from '../episode-video-selection';
import {cardImage,readVideoPrompt,readVideoSubmission,saveVideoPrompt} from '../media-api';
import {exportSummary,sourceLabels,type ExportVariant,createPackageTracker,beginApprovedExport,isLatestApprovedExport,onApprovedExportReceipt,announceApprovedExportReceipt,type ExportPackage} from '../approved-export';
import {episodeDownload,prepareExportPackage,latestExportPackage,readExportPackage,openExportFolder,getExportSettings,saveExportSettings} from '../media-api';
import {approveVideoApi,approveAllVideosApi,exportApprovedEpisodes,exportEpisodeVideo,generateAllVideos,generateVideos,getBulkVideoProgress,getMediaVideos,getMediaVideoStatus,mediaError,mediaStatus,pollOriginalMediaJob,type MediaMode,type MediaObject,type MediaPreflight,type MediaVideos} from '../media-api';
const {project,episode,episodes,episodeLabel,chooseEpisode,assets,assetName,anyDirty,busy,adopt,refreshCurrent}=useFlow();
function videoStage(job:any){if(job.worker_disconnected)return '执行租约已失效，保留原回执';if(job.status!=='RUNNING')return '';return ({local_stage_recovery:'核对中断记录',recovering_original:'接续原任务',preparing_inputs:'准备参考素材',prepare:'准备模型输入',switching_service:'切换本地服务',starting_sample:'启动采样',sample:'视频采样',releasing_models:'释放采样模型',decode:'音视频解码',retrying_decode:'沿用采样重新解码',saving:'保存视频结果'} as Record<string,string>)[job.media_progress?.stage]||'正在处理，等待阶段信息';}
const exportVariant=ref<ExportVariant>('prefer_clean');
const exportSubmitting=ref(false), exportTracking=ref(false), exportChecking=ref(false), exportArchiveReady=ref(false), exportReadyId=ref(''), exportReceipt=ref('');
const preflight=ref<MediaPreflight|null>(null),videos=ref<MediaVideos|null>(null),mode=ref<MediaMode|null>(null),selected=ref<string[]>([]),loading=ref(false),submitting=ref(false),error=ref(''),notice=ref('');
const selectedEpisodes=ref<string[]>([]),episodeBatchProgress=ref('');
const projectPrepare=ref('');
const approvalProjects=ref<string[]>([]);
const approvingAll=computed(()=>Boolean(project.value?.id&&approvalProjects.value.includes(project.value.id)));
let generation=0,lastCheckedAt=0,controller:AbortController|undefined;
const requestIds=new Map<string,string>();
type EpisodeProgress={total:number,finished:number,approved:number,refsMissing?:number,otherMissing?:boolean};
const episodeProgress=ref<Record<string,EpisodeProgress>>({});
const projectVideoStatus=ref<any>(null),progressReadError=ref(false);
const exportMode=computed<MediaMode|null>(()=>mode.value||projectVideoStatus.value?.mode||null);
const exportLocked=computed(()=>submitting.value||busy.value||anyDirty.value||exportSettingsBusy.value||!exportMode.value);
let progressController:AbortController|undefined,progressTimer:ReturnType<typeof setTimeout>|undefined;
function recordProgress(eid:string,data:MediaVideos){
 const rows=data.preflight?.segments;if(!Array.isArray(rows))return;
 const ids=new Set(rows.map(s=>s.segment_id).filter(Boolean));
 const done=new Set((data.items||data.videos||[]).filter(v=>ids.has(v.segment_id)&&v.status==='SUCCEEDED'&&!v.stale&&mediaUrl(v)).map(v=>v.segment_id));
 const issues=[...(data.preflight?.missing||[]),...rows.flatMap(s=>s.missing||[])];
 const imageCodes=new Set(['APPROVED_IMAGE_REQUIRED','VIDEO_REFERENCE_REQUIRED']);
 const refsMissing=issues.filter(m=>imageCodes.has(m.code)).length;
 const otherMissing=issues.some(m=>!imageCodes.has(m.code))||(!data.preflight.ready&&!refsMissing)||rows.some(s=>!s.ready&&!(s.missing||[]).some((m:MediaObject)=>imageCodes.has(m.code)));
 const approved=new Set((data.items||[]).filter((v:MediaObject)=>done.has(v.segment_id)&&v.approved).map((v:MediaObject)=>v.segment_id)).size;
 episodeProgress.value={...episodeProgress.value,[eid]:{total:ids.size,finished:done.size,approved,refsMissing,otherMissing}};
}
function stopProgress(){progressController?.abort();progressController=undefined;if(progressTimer)clearTimeout(progressTimer);progressTimer=undefined;}
async function readProgress(pid:string,eid:string,g:number){
 if(!live(g,pid,eid)||progressController)return;
 const c=new AbortController();progressController=c;
 let next=12000;
 try{
  const data=await getMediaVideoStatus(pid,eid,c.signal);if(!live(g,pid,eid))return;
  projectVideoStatus.value=data;progressReadError.value=false;
  next=data.active?4000:12000;
  const selectedProgress=episodeProgress.value[eid];
  episodeProgress.value={...data.episodes,...(selectedProgress?.refsMissing!==undefined&&data.episodes[eid]?{[eid]:{...data.episodes[eid],refsMissing:selectedProgress.refsMissing,otherMissing:selectedProgress.otherMissing}}:{})};
  const detail=videos.value;
  if(!controller&&!submitting.value&&!busy.value&&
     (!detail||data.mode!==mode.value||data.episode_token!==detail.episode_token||
      (data.version!==detail.version&&Date.now()-lastCheckedAt>=15000))){
   void load(Boolean(detail));
  }else if(detail&&Object.keys(data.progress).length){
   videos.value={...detail,jobs:detail.jobs.map(j=>data.progress[j.id]?{...j,...data.progress[j.id]}:j)};
  }
 }catch(e:any){if(e.name!=='AbortError'&&live(g,pid,eid))progressReadError.value=true;}
 finally{
  if(progressController===c)progressController=undefined;
  if(live(g,pid,eid)){
   progressTimer=setTimeout(()=>{
    progressTimer=undefined;
    void readProgress(pid,eid,g);
   },next);
  }
 }
}
function startVideoReads(){
 const pid=project.value?.id,eid=episode.value;
 if(!pid||!eid)return;
 if(!progressTimer&&!progressController)void readProgress(pid,eid,generation);
 if(!controller)void load(Boolean(videos.value));
}
const promptDialog=ref(false),promptSegment=ref(''),promptText=ref(''),promptData=ref<MediaObject|null>(null),promptBusy=ref(false),promptError=ref('');
const storyboardSegment=ref(''),storyboardView=ref<{shots:MediaObject[];dialogue:MediaObject[][]}|null>(null);
const storyboardError=ref(''),storyboardClose=ref<HTMLButtonElement|null>(null);
let storyboardRead:AbortController|undefined;
let storyboardCache:{pid:string;eid:string;version:number;board:MediaObject}|undefined;
function closeStoryboard(){
 storyboardRead?.abort();
 storyboardRead=undefined;
 storyboardSegment.value='';
 storyboardView.value=null;
 storyboardError.value='';
}
async function openStoryboard(sid:string){
 const pid=project.value?.id,eid=episode.value,version=project.value?.version;
 if(!pid||!eid)return;
 closeStoryboard();
 storyboardSegment.value=sid;
 const read=new AbortController();
 storyboardRead=read;
 await nextTick();
 if(read.signal.aborted)return;
 storyboardClose.value?.focus();
 try{
  let board=storyboardCache?.pid===pid&&storyboardCache.eid===eid&&storyboardCache.version===version?storyboardCache.board:undefined;
  if(!board){
   const saved=await api('/projects/'+encodeURIComponent(pid)+'/workspace/'+encodeURIComponent(eid)+'/overview',{signal:read.signal});
   if(read.signal.aborted)return;
   board=saved.workspace_episode===eid?saved.storyboards?.[eid]:undefined;
   if(board)storyboardCache={pid,eid,version:saved.version,board};
  }
  const row=board?.technical?.segments?.find((item:MediaObject,index:number)=>
   (item.segment_id||'SEG'+String(index+1).padStart(4,'0'))===sid);
  const shots=(row?.segment||row)?.shots;
  if(!Array.isArray(shots)||!shots.length)throw Error('未找到当前视频段的已保存分镜。');
  storyboardView.value={shots,dialogue:shots.map((shot,index)=>board?.director_dialogue?.[sid]?.[index]||shot.dialogue||[])};
 }catch(e:any){
  if(!read.signal.aborted)storyboardError.value=e.message||'读取本段分镜失败。';
 }
}
const submissionDialog=ref(false),submissionData=ref<MediaObject|null>(null),submissionError=ref('');
const enlargedVideo=ref<MediaObject|null>(null);
const videoDimensions=ref<Record<string,{width:number;height:number}>>({});
async function openPrompt(sid:string){if(!project.value||!episode.value)return;promptDialog.value=true;promptSegment.value=sid;promptData.value=null;promptError.value='';promptBusy.value=true;try{const data=await readVideoPrompt(project.value.id,episode.value,sid);promptData.value=data;promptText.value=data.editable_prompt;}catch(e:any){promptError.value=e.message;}finally{promptBusy.value=false;}}
async function savePrompt(){if(!project.value||!episode.value||!promptData.value)return;promptBusy.value=true;promptError.value='';try{const data=await saveVideoPrompt(project.value.id,episode.value,promptSegment.value,{expected_version:promptData.value.project_version,base_input_sha256:promptData.value.base_input_sha256,text:promptText.value});promptData.value=data;notice.value='提示词已保存。';promptDialog.value=false;await refreshCurrent();await load();}catch(e:any){promptError.value=e.message;}finally{promptBusy.value=false;}}
const segments=computed(()=>preflight.value?.segments||[]);
async function regenerateSegment(sid:string){
 if(locked.value||segmentBusy(sid)||unconfirmedSegment(sid)||!project.value||!episode.value||!mode.value)return;
 const pid=project.value.id,eid=episode.value,g=generation;
 submitting.value=true;error.value='';notice.value='';
 try{
  const data=await generateVideos(pid,{expected_version:preflight.value?.version??project.value.version,
   request_id:crypto.randomUUID(),expected_provider_mode:mode.value,episode_id:eid,segment_ids:[sid],compact_result:true});
  if(live(g,pid,eid)){
   if(project.value)project.value.version=data.version;
   notice.value='本段已重新加入视频队列，原有结果保留。';await load();
  }
 }catch(e:any){if(live(g,pid,eid))error.value=e.message;}
 finally{if(live(g,pid,eid))submitting.value=false;}
}
const episodeReady=computed(()=>Boolean(preflight.value?.ready && segments.value.length && segments.value.every(s=>s.ready)));
const jobs=computed(()=>orderBySegments(videos.value?.jobs||[],segments.value));
const results=computed<MediaObject[]>(()=>orderBySegments(videos.value?.items||videos.value?.videos||[],segments.value));
function segmentJobs(sid:string){return jobs.value.filter(j=>j.segment_id===sid).slice().sort((a,b)=>(b.created_at||0)-(a.created_at||0));}
function segmentBusy(sid:string){return segmentJobs(sid).some(j=>['QUEUED','RUNNING'].includes(j.status));}
function segmentResult(sid:string){
 const values=results.value.filter(v=>v.segment_id===sid);
 const selectedJobId=videos.value?.selected?.[sid];
 const current=values.find(v=>v.job_id===selectedJobId&&v.status==='SUCCEEDED'&&!v.stale&&mediaUrl(v));
 if(current)return current;
 const order=segmentJobs(sid).map(j=>j.id);
 values.sort((a,b)=>order.indexOf(a.job_id)-order.indexOf(b.job_id));
 return values.find(v=>v.status==='SUCCEEDED'&&!v.stale&&mediaUrl(v))||values.find(v=>mediaUrl(v));
}
function recoveredCandidates(sid:string){
 return (videos.value?.recovered_candidates||[]).filter(v=>v.segment_id===sid&&mediaUrl(v));
}
function recoveredCandidateId(v:MediaObject){
 return v.id||v.job_id||v.output?.recovered_from_job_id;
}
function segmentJob(sid:string){return segmentJobs(sid).find(j=>['RUNNING','QUEUED'].includes(j.status))||segmentJobs(sid)[0];}
function unconfirmedSegment(sid:string){
 const fingerprint=segments.value.find(s=>s.segment_id===sid)?.input_sha256;
 return segmentJobs(sid).find(j=>j.kind==='media_video'&&j.status==='UNKNOWN'&&j.media_fingerprint===fingerprint
  &&!segmentJobs(sid).some(p=>p.kind==='media_poll'&&p.source_job_id===j.id&&(p.status==='SUCCEEDED'||p.original_request_resolved)));
}
async function openSubmission(sid:string,jid:string){
 const pid=project.value?.id,eid=episode.value,g=generation;if(!pid||!eid)return;
 submissionDialog.value=true;submissionData.value=null;submissionError.value='';
 try{const result=await readVideoSubmission(pid,eid,sid,jid);if(live(g,pid,eid)&&submissionDialog.value)submissionData.value=result;}
 catch(e:any){if(live(g,pid,eid)&&submissionDialog.value)submissionError.value=e.message;}
}
const finishedCount=computed(()=>segments.value.filter(s=>{const v=segmentResult(s.segment_id);return v&&v.status==='SUCCEEDED'&&!v.stale&&mediaUrl(v)}).length);
const approvedCount=computed(()=>segments.value.filter(s=>{const v=segmentResult(s.segment_id);return v&&!v.stale&&v.approved}).length);
const remainingSegments=computed(()=>remainingEpisodeSegments(segments.value,results.value).filter(id=>!unconfirmedSegment(id)));
const active=computed(()=>jobs.value.some(j=>['QUEUED','RUNNING'].includes(j.status)));
const exports=computed<MediaObject[]>(()=>videos.value?.exports||[]);
const exportMissing=computed(()=>segments.value.filter(s=>!results.value.some(v=>v.segment_id===s.segment_id&&v.status==='SUCCEEDED'&&!v.stale&&mediaUrl(v))));
const exportReady=computed(()=>videos.value?.export_preflight ? videos.value.export_preflight.ready : segments.value.length>0&&!exportMissing.value.length);
const groupedIssues=computed(()=>groupIssues(preflight.value?.missing||[]));
const preflightSummary=computed(()=>{const items=groupedIssues.value;const refs=new Set(items.filter((m:MediaObject)=>m.code==='APPROVED_IMAGE_REQUIRED'&&m.asset_id).map((m:MediaObject)=>m.asset_id));return {references:refs.size,other:items.filter((m:MediaObject)=>!(m.code==='APPROVED_IMAGE_REQUIRED'&&m.asset_id)).length};});
const exportIssues=computed<MediaObject[]>(()=>videos.value?.export_preflight?.missing || exportMissing.value.map(s=>({segment_id:s.segment_id,message:'尚缺当前已完成视频片段'})));
const exporting=computed(()=>exports.value.some(v=>['QUEUED','RUNNING'].includes(v.status))||jobs.value.some(j=>j.kind==='media_export'&&['QUEUED','RUNNING'].includes(j.status)));
const locked=computed(()=>submitting.value||busy.value||anyDirty.value||!mode.value||loading.value);
const selectedReady=computed(()=>selected.value.length>0&&selected.value.every(id=>segments.value.some(s=>s.segment_id===id&&s.ready)&&!unconfirmedSegment(id)));
function issueAsset(id:string){const a=assets.value.find((item:MediaObject)=>(item.asset_id||item.id)===id);return a?assetName(a):'资产';}
function issueSegments(row:MediaObject){const labels=row.segment_ids.map((id:string)=>{const i=segments.value.findIndex(s=>s.segment_id===id);return i>=0?'第 '+(i+1)+' 段':'未知段';});if(row.whole_episode)labels.push('本集');return labels.join('、');}
function live(g:number,pid:string,eid:string){return generation===g&&project.value?.id===pid&&episode.value===eid;}
function stop(){stopProgress();closeStoryboard();generation++;controller?.abort();controller=undefined;loading.value=false;projectPrepare.value='';}
function toggle(id:string){selected.value=selected.value.includes(id)?selected.value.filter(x=>x!==id):[...selected.value,id];}
function mediaUrl(item:MediaObject){return item.url||item.output?.url||item.candidate?.url;}
function savedVideoRatio(item:MediaObject){
 const saved=videoDimensions.value[mediaUrl(item)]||item.output||item;
 const width=Number(saved.width),height=Number(saved.height);
 const ratio=Number.isFinite(width)&&Number.isFinite(height)&&width>0&&height>0
  ?width/height:null;
 return ratio;
}
function videoFrame(item:MediaObject){
 const ratio=savedVideoRatio(item)??(project.value?.video_aspect==='9:16'?736/1280:1280/736);
 return {'--video-ratio':String(ratio)};
}
function readVideoDimensions(item:MediaObject,event:Event){
 const video=event.currentTarget as HTMLVideoElement;
 if(video.videoWidth&&video.videoHeight){
  videoDimensions.value[mediaUrl(item)]={width:video.videoWidth,height:video.videoHeight};
 }
}
function loadPreviewMetadata(item:MediaObject|undefined,event:Event){
 const detail=event.currentTarget as HTMLDetailsElement;
 if(!detail.open||!item||savedVideoRatio(item))return;
 const video=detail.querySelector('video');
 if(video&&video.readyState===0&&video.preload==='none'){
  video.preload='metadata';
  video.load();
 }
}
function auditStatus(status:string){return ({'图片':'图片匹配','文字替代':'文字替代','未解决':'未解决',unknown:'未知',matched:'图片匹配',image_matched:'图片匹配',text_substituted:'文字替代',unresolved:'未解决'} as Record<string,string>)[status]||'未知';}
function auditType(type:string){return ({person:'人物',scene:'场景',prop:'道具'} as Record<string,string>)[type]||type||'引用';}
async function load(silent=false){
 const pid=project.value?.id,eid=episode.value;if(!pid||!eid)return;const g=generation;controller?.abort();const c=new AbortController();controller=c;loading.value=!silent;
 try{const data=await getMediaVideos(pid,eid,c.signal);if(!live(g,pid,eid)||controller!==c)return;const check=data.preflight as MediaPreflight;if(!check)throw Error('视频检查结果不完整，请刷新重试。');preflight.value=check;videos.value=data;mode.value=data.mode;recordProgress(eid,data);
  lastCheckedAt=Date.now();
  selected.value=selected.value.filter(id=>check.segments.some(s=>s.segment_id===id));
  if(!silent)error.value='';
 }catch(e:any){if(live(g,pid,eid)&&controller===c&&e.name!=='AbortError')error.value=e.message;}finally{if(controller===c){controller=undefined;loading.value=false;}}
}
async function generate(){
 if(locked.value||!project.value||!episode.value||!selectedReady.value||!mode.value)return;const pid=project.value.id,eid=episode.value,g=generation;const expected_version=preflight.value?.version??project.value.version;const ids=[...selected.value].sort();const key=JSON.stringify([pid,eid,expected_version,ids,mode.value]);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}submitting.value=true;error.value='';notice.value='';
 try{const data=await generateVideos(pid,{expected_version,request_id,expected_provider_mode:mode.value,episode_id:eid,segment_ids:ids,compact_result:true});requestIds.delete(key);if(!live(g,pid,eid))return;if(data.project&&!anyDirty.value)adopt(data.project,false);else if(project.value)project.value.version=data.version;notice.value=`已将 ${data.jobs.length} 个视频任务加入当前集队列。失败或状态未知时不会自动重试。`;await load();}catch(e:any){if(live(g,pid,eid)){error.value=e.message;if(e.details)error.value+=' '+mediaError(e.details);}}finally{if(live(g,pid,eid))submitting.value=false;}
}
async function generateEpisode(){
 if(locked.value||!project.value||!episode.value||!remainingSegments.value.length||!mode.value)return;
 const pid=project.value.id,eid=episode.value,g=generation,expected_version=preflight.value.version??project.value.version;
 const key=JSON.stringify([pid,eid,expected_version,'entire_episode',mode.value]);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}submitting.value=true;error.value='';notice.value='';
 try{const data=await generateVideos(pid,{expected_version,request_id,expected_provider_mode:mode.value,episode_id:eid,segment_ids:remainingSegments.value,compact_result:true});requestIds.delete(key);if(!live(g,pid,eid))return;if(data.project&&!anyDirty.value)adopt(data.project,false);else if(project.value)project.value.version=data.version;notice.value=`已将本集 ${data.jobs.length} 段视频加入队列。`;await load();}catch(e:any){if(live(g,pid,eid))error.value=e.message;}finally{if(live(g,pid,eid))submitting.value=false;}
}
async function generateSelectedEpisodes(){
 if(locked.value||!project.value||!selectedEpisodes.value.length)return;
 const pid=project.value.id,ids=episodes.value.map(e=>e.id).filter(id=>selectedEpisodes.value.includes(id));
 submitting.value=true;error.value='';notice.value='';let added=0;const skipped:string[]=[];
 try{
  for(let i=0;i<ids.length;i++){
   if(project.value?.id!==pid)break;
   const eid=ids[i];episodeBatchProgress.value=`正在检查 ${i+1}/${ids.length} 集：${episodeLabel(eid)}`;
   try{
    const data=await getMediaVideos(pid,eid);const items=data.items||data.videos||[];
    const rows=remainingEpisodeSegments(data.preflight?.segments||[],items).filter(sid=>{
     const fingerprint=data.preflight?.segments.find((s:MediaObject)=>s.segment_id===sid)?.input_sha256;
     const prior=data.jobs.filter(j=>j.segment_id===sid);
     return !prior.some(j=>j.kind==='media_video'&&j.status==='UNKNOWN'&&j.media_fingerprint===fingerprint
      &&!prior.some(p=>p.kind==='media_poll'&&p.source_job_id===j.id&&(p.status==='SUCCEEDED'||p.original_request_resolved)));
    });
    if(!rows.length){skipped.push(`${episodeLabel(eid)}：无待生成片段`);continue;}
    const result=await generateVideos(pid,{expected_version:data.version,request_id:crypto.randomUUID(),expected_provider_mode:data.mode,episode_id:eid,segment_ids:rows,compact_result:true});
    added+=result.jobs.length;if(project.value?.id===pid)project.value.version=result.version;
    if((data.preflight?.segments||[]).some((s:MediaObject)=>!s.ready))skipped.push(`${episodeLabel(eid)}：部分片段缺少前置条件`);
   }catch(e:any){skipped.push(`${episodeLabel(eid)}：${e.message||'提交失败'}`);}
  }
  if(project.value?.id===pid){notice.value=`已加入 ${added} 段视频。`+(skipped.length?` ${skipped.join('；')}。`:'');selectedEpisodes.value=[];await load();}
 }finally{submitting.value=false;episodeBatchProgress.value='';}
}
async function queryOriginal(j:any){
 if(locked.value||!project.value||!mode.value||j.status!=='UNKNOWN'||!j.provider_request_id)return;
 const pid=project.value.id,eid=episode.value,g=generation,expected_version=videos.value?.version??project.value.version;
 const key=JSON.stringify([pid,expected_version,'poll',j.id]);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}submitting.value=true;error.value='';
 try{await pollOriginalMediaJob(pid,j.id,{expected_version,request_id,expected_provider_mode:mode.value,compact_result:true});requestIds.delete(key);if(!live(g,pid,eid))return;notice.value='原任务查询已入队。';await load();}catch(e:any){if(live(g,pid,eid))error.value=e.message;}finally{if(live(g,pid,eid))submitting.value=false;}
}
async function approveAllVideos(){
 if(locked.value||approvingAll.value||!project.value)return;
 const pid=project.value.id,expected_version=videos.value?.version??project.value.version;
 const key=JSON.stringify([pid,expected_version,'approve_all_videos']);let request_id=requestIds.get(key);
 if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}
 approvalProjects.value=[...approvalProjects.value,pid];error.value='';notice.value='';
 try{
  const data=await approveAllVideosApi(pid,{expected_version,request_id,compact_result:true});
  requestIds.delete(key);
  if(project.value?.id!==pid)return;
  const {approved,skipped}=data.summary,existing=data.summary.already_approved||[];
  notice.value=`新批准 ${approved.length} 段，已有批准记录 ${existing.length} 段。`+
   (skipped.length?`未批准 ${skipped.length} 段：`+skipped.slice(0,5).map(x=>`${x.episode_id} ${x.segment_id}（${x.reason}）`).join('、')+(skipped.length>5?' 等。':'。'):'');
  // Apply the small receipt immediately; polling reconciles the remaining
  // episode counts and any independently completed generation.
  if(videos.value){
   const accepted=new Set([...approved,...existing]);
   const items=videos.value.items||[];
   const selectedBySegment=new Map(items.filter(v=>accepted.has(v.job_id)&&!v.stale).map(v=>[v.segment_id,v.job_id]));
   videos.value={...videos.value,items:items.map(v=>selectedBySegment.has(v.segment_id)?{...v,approved:selectedBySegment.get(v.segment_id)===v.job_id}:v)};
   recordProgress(episode.value,videos.value);
  }
 }catch(e:any){if(project.value?.id===pid)error.value=e.message;}
 finally{approvalProjects.value=approvalProjects.value.filter(id=>id!==pid);}
}
async function approveSegment(v:MediaObject){
 if(locked.value||approvingAll.value||!project.value||!v||v.stale||v.status!=='SUCCEEDED')return;
 const pid=project.value.id,eid=episode.value,g=generation;submitting.value=true;error.value='';
 try{await approveVideoApi(pid,v.job_id,{expected_version:videos.value?.version??project.value.version,request_id:crypto.randomUUID()});if(live(g,pid,eid)){notice.value='本段已确认。';await load(true);}}catch(e:any){if(live(g,pid,eid))error.value=e.message;}finally{if(live(g,pid,eid))submitting.value=false;}
}
async function generateProject(){
 if(locked.value||!project.value||!mode.value)return;
 const pid=project.value.id,eid=episode.value,g=generation,expected_version=videos.value?.version??project.value.version;
 const key=JSON.stringify([pid,expected_version,'all_videos']);
 const request_id=requestIds.get(key)??crypto.randomUUID();
 requestIds.set(key,request_id);
 submitting.value=true;error.value='';notice.value='';projectPrepare.value='正在准备全剧…';
 const progressAbort=new AbortController();
 let timer:ReturnType<typeof setTimeout>|undefined;
 async function poll(){
  if(progressAbort.signal.aborted||!live(g,pid,eid))return;
  try{
   const row=await getBulkVideoProgress(pid,request_id,progressAbort.signal);
   if(progressAbort.signal.aborted||!live(g,pid,eid))return;
   if(row.stage==='enqueueing')projectPrepare.value=`正在提交 ${row.ready??0} 段…`;
   else if(row.stage==='preparing'&&row.total)projectPrepare.value=`正在准备第 ${row.episode} / ${row.total} 集…`;
  }catch{/* The submission response remains authoritative if progress is unavailable. */}
  if(!progressAbort.signal.aborted&&live(g,pid,eid))timer=setTimeout(poll,900);
 }
 timer=setTimeout(poll,250);
 try{
  const data=await generateAllVideos(pid,{expected_version,request_id,expected_provider_mode:mode.value,compact_result:true});
  requestIds.delete(key);
  progressAbort.abort();
  if(!live(g,pid,eid))return;
  projectPrepare.value='';
  if(data.project&&!anyDirty.value)adopt(data.project,false);
  notice.value=`已追加 ${data.jobs.length} 段；${["COMPLETED","ALREADY_QUEUED","RESULT_UNCONFIRMED","PREFLIGHT_FAILED"].map((code,index)=>["已完成","已排队或执行中","结果待确认","预检未通过"][index]+" "+(data.skipped||[]).filter(row=>row.code===code).length).join("，")}。`;
  await load();
 }catch(e:any){if(live(g,pid,eid))error.value=e.message;}
 finally{
  progressAbort.abort();
  if(timer!==undefined)clearTimeout(timer);
  if(live(g,pid,eid)){submitting.value=false;projectPrepare.value='';}
 }
}
let exportViewActive=true,exportSubmissionEpoch=0,archiveController:AbortController|undefined;
const exportPackage=ref<ExportPackage|null>(null),exportMessage=ref(''),exportDirectory=ref(''),exportSettingsRevision=ref(0),exportSettingsBusy=ref(false);
const exportPercent=computed(()=>exportPackage.value?.bytes_total?Math.min(100,Math.floor(100*exportPackage.value.bytes_done/exportPackage.value.bytes_total)):0);
function packageLabel(row:ExportPackage){
 if(row.state==='FAILED'||row.state==='INTERRUPTED')return row.error||'导出失败，请重新导出。';
 if(row.state==='READY'||row.state==='PARTIAL')return exportSummary(row);
 if(row.stage==='subtitles'){
  const waiting=row.waiting_episodes||[];
  const episodes=waiting.slice(0,4).map(eid=>eid.replace(/^EP0*(\d+)$/,'第 $1 集')).join('、');
  return '正在等待去字幕完成 · '+episodes+(waiting.length>4?'等 '+waiting.length+' 集':'')+'，完成后自动保存。';
 }
 if(row.stage==='selecting')return row.variant==='original'?'正在核对原片…':'正在匹配各集去字幕副本…';
 if(row.stage==='merging')return `正在合并整集 ${row.files_done}/${row.files_total}…`;
 if(row.stage==='copying')return `正在保存整集视频 ${exportPercent.value}% · ${row.files_done}/${row.files_total} 集`;
 return ({checking:'正在核对已批准集数…',waiting_copy:'等待保存整集视频…',verifying:'正在核对导出结果…'} as Record<string,string>)[row.stage]||'正在导出…';
}
async function saveExportDirectory(){
 if(!project.value||exportSettingsBusy.value)return;const pid=project.value.id;exportSettingsBusy.value=true;
 try{const result=await saveExportSettings(pid,exportDirectory.value,exportSettingsRevision.value);if(project.value?.id===pid){exportDirectory.value=result.directory;exportSettingsRevision.value=result.revision;exportMessage.value='导出位置已保存。';}}
 catch(e:any){if(project.value?.id===pid)error.value=e.message;}finally{exportSettingsBusy.value=false;}
}
async function showExportFolder(){if(!project.value||!exportPackage.value)return;try{await openExportFolder(project.value.id,exportPackage.value.id);}catch(e:any){error.value=e.message;}}
const exportTracker=createPackageTracker({read:readExportPackage,update:(row,auto)=>{
 exportPackage.value=row;exportChecking.value=false;exportTracking.value=['QUEUED','RUNNING'].includes(row.state);exportArchiveReady.value=['READY','PARTIAL'].includes(row.state);exportMessage.value=packageLabel(row);

 if(['FAILED','INTERRUPTED'].includes(row.state))error.value=row.error||'导出失败，请重新导出。';
},failed:message=>{exportChecking.value=false;exportTracking.value=false;error.value=message;}});
function stopApprovedExports(){exportTracker.stop();archiveController?.abort();exportSubmissionEpoch++;exportChecking.value=false;exportTracking.value=false;exportSubmitting.value=false;}
async function restoreApprovedExports(pid:string){
 const epoch=exportSubmissionEpoch;archiveController?.abort();const c=new AbortController();archiveController=c;exportChecking.value=true;
 try{const [result,settings]=await Promise.all([latestExportPackage(pid,c.signal),getExportSettings(pid,c.signal)]);if(c.signal.aborted||epoch!==exportSubmissionEpoch||!exportViewActive||project.value?.id!==pid)return;
  exportChecking.value=false;exportDirectory.value=settings.directory;exportSettingsRevision.value=settings.revision;if(result.export){exportReceipt.value=result.export.request_id;exportTracker.start(pid,result.export.id,false);}
 }catch(e:any){if(!c.signal.aborted&&epoch===exportSubmissionEpoch){exportChecking.value=false;error.value=e.message;}}
}
const stopReceiptListener=onApprovedExportReceipt((pid,_rid)=>{if(exportViewActive&&!exportSubmitting.value&&project.value?.id===pid)void restoreApprovedExports(pid);});
async function exportProject(){
 if(exportLocked.value||exportSubmitting.value||exportTracking.value||!project.value||!exportMode.value)return;
 stopApprovedExports();exportPackage.value=null;exportArchiveReady.value=false;exportMessage.value='正在提交整集导出…';
 const pid=project.value.id,variant=exportVariant.value,modeAtStart=exportMode.value,epoch=exportSubmissionEpoch,ticket=beginApprovedExport(pid),expected_version=projectVideoStatus.value?.version??videos.value?.version??project.value.version;
 const key=JSON.stringify([pid,expected_version,'approved_exports',variant]);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}
 exportSubmitting.value=true;error.value='';notice.value='';
 try{
  if(exportDirectory.value.trim()){const setting=await saveExportSettings(pid,exportDirectory.value,exportSettingsRevision.value);if(project.value?.id===pid)exportSettingsRevision.value=setting.revision;}
  await exportApprovedEpisodes(pid,{expected_version,request_id,expected_provider_mode:modeAtStart,compact_result:true});
  const row=await prepareExportPackage(pid,request_id,variant);requestIds.delete(key);if(!isLatestApprovedExport(pid,ticket))return;
  if(!exportViewActive||project.value?.id!==pid){announceApprovedExportReceipt(pid,request_id);return;}
  exportReceipt.value=request_id;exportTracker.start(pid,row.id,epoch===exportSubmissionEpoch);
 }catch(e:any){if(exportViewActive&&project.value?.id===pid&&epoch===exportSubmissionEpoch){error.value=e.message;exportMessage.value='导出未完成，请重试。';}}
 finally{if(exportViewActive&&project.value?.id===pid&&epoch===exportSubmissionEpoch)exportSubmitting.value=false;}
}
async function mergeEpisode(){
 if(locked.value||!project.value||!episode.value||!mode.value||!exportReady.value||exporting.value)return;
 const pid=project.value.id,eid=episode.value,g=generation,expected_version=videos.value?.version??project.value.version;
 const key=JSON.stringify([pid,eid,expected_version,'export',mode.value]);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}submitting.value=true;error.value='';notice.value='';
 try{await exportEpisodeVideo(pid,{expected_version,request_id,expected_provider_mode:mode.value,episode_id:eid,compact_result:true});requestIds.delete(key);if(!live(g,pid,eid))return;notice.value='整集合并已入队。';await load();}catch(e:any){if(live(g,pid,eid)){error.value=e.message;if(e.details)error.value+=' '+mediaError(e.details);}}finally{if(live(g,pid,eid))submitting.value=false;}
}
watch(()=>project.value?.id,(pid)=>{stopApprovedExports();exportVariant.value='prefer_clean';exportReadyId.value='';exportArchiveReady.value=false;exportReceipt.value='';exportPackage.value=null;exportMessage.value='';exportDirectory.value='';if(pid&&exportViewActive)restoreApprovedExports(pid);selectedEpisodes.value=[];episodeProgress.value={};projectVideoStatus.value=null;progressReadError.value=false;videoDimensions.value={};},{immediate:true});
watch([()=>project.value?.id,()=>episode.value],()=>{stop();enlargedVideo.value=null;promptDialog.value=false;promptData.value=null;submissionDialog.value=false;submissionData.value=null;preflight.value=null;videos.value=null;mode.value=null;selected.value=[];submitting.value=false;error.value='';notice.value='';if(exportViewActive)startVideoReads();},{immediate:true});
onActivated(()=>{const wasInactive=!exportViewActive;exportViewActive=true;if(wasInactive&&project.value?.id)restoreApprovedExports(project.value.id);submitting.value=false;startVideoReads();});
onDeactivated(()=>{exportViewActive=false;stopApprovedExports();stop();});
onBeforeUnmount(()=>{exportViewActive=false;stopReceiptListener();stopApprovedExports();stop();});
</script>
<template>
 <div v-if="!project" class="panel empty">请先选择项目。</div><template v-else>
 <ProjectVideoProgress :episodes="projectVideoStatus?.episodes||{}" :episode-count="episodes.length" :queue="projectVideoStatus?.queue_summary" :loaded="Boolean(projectVideoStatus)||!episodes.length" :error="progressReadError" />
 <SubtitlePostprocess ref="subtitlePanel" :project-id="project.id" />
 <div class="section-title"><div><h2>全剧操作</h2></div><div class="actions"><button class="primary" :disabled="locked" :aria-busy="Boolean(projectPrepare)" @click="generateProject"><span aria-live="polite">{{ projectPrepare||'生成全剧视频' }}</span></button><button class="primary" :disabled="locked||approvingAll" @click="approveAllVideos">{{ approvingAll?'正在批准已生成视频…':'批准全部已生成视频' }}</button><button class="primary" :disabled="exportLocked||approvingAll||exportSubmitting||exportTracking" @click="exportProject">{{ exportSubmitting?'正在提交…':exportTracking?'正在导出…':'导出已批准集数' }}</button></div></div>
 <div v-if="exportChecking||exportMessage" class="export-package-status" role="status"><span>{{exportChecking?'正在读取导出状态…':exportMessage}}</span><progress v-if="exportPackage?.stage==='copying'" :value="exportPackage.bytes_done" :max="exportPackage.bytes_total||1"></progress></div>
 <div class="export-variant">
  <ExportVariantPicker v-model="exportVariant" :disabled="exportTracking||exportSubmitting" />
  <span class="subtle">{{exportVariant==='original'?'批量和单集均导出原片。':'批量导出会等待去字幕，换片后自动补做。未检测或未检出字幕时用原片。'}}</span>
 </div>
 <div class="export-directory"><label>视频导出位置<input v-model="exportDirectory" :disabled="exportSettingsBusy||exportTracking||exportSubmitting" placeholder="例如 E:\视频导出\项目名称"></label><button :disabled="exportSettingsBusy||exportChecking||exportTracking||exportSubmitting||!exportDirectory" @click="saveExportDirectory">保存位置</button></div>
 <details v-if="exportPackage?.issues && Object.keys(exportPackage.issues).length" class="inline-error"><summary>未导出 {{Object.keys(exportPackage.issues).length}} 集，查看原因</summary>
   <p v-for="(reason,eid) in exportPackage.issues" :key="eid">{{episodeLabel(String(eid))}} · {{reason}}</p>
 </details>
 <div v-if="exportArchiveReady && exportPackage"><p>{{ exportPackage.directory }}</p><button @click="showExportFolder">打开文件夹</button><details><summary>导出明细 · {{exportPackage.files.length}} 集</summary>
   <div v-for="file in exportPackage.files" :key="file.path" class="export-row"><span>{{file.filename}}</span>
    <strong :class="{fallback:file.source&&!['clean','no_subtitles','original'].includes(file.source)}">{{sourceLabels[file.source||'original']}}</strong>
   </div></details></div><button v-else-if="!exportTracking && !exportChecking && project && exportReceipt" class="ghost" @click="restoreApprovedExports(project.id)">刷新导出状态</button><section class="panel"><div class="video-toolbar"><label>制作集数<select :value="episode" :disabled="submitting||anyDirty||busy" @change="chooseEpisode(($event.target as HTMLSelectElement).value)"><option v-for="e in episodes" :key="e.id" :value="e.id">{{ episodeLabel(e.id) }} · {{ e.id }}</option></select></label><button class="primary" :disabled="locked||!remainingSegments.length" @click="generateEpisode">生成当前集视频</button><button class="ghost" :disabled="loading||submitting||!episode" @click="load()">{{ loading?'检查中…':'刷新检查和队列' }}</button></div>
 
 <p v-if="anyDirty" class="inline-error">请先保存修改再制作视频。</p><p v-if="error" class="inline-error" role="alert">{{ error }}</p><p v-if="notice" class="media-notice" role="status">{{ notice }}</p>
 <div v-if="preflight" class="video-preflight"><h3>前置检查 <span class="chip" :class="episodeReady?'good':'warn'">{{ episodeReady?'当前集已就绪':'需要补齐' }}</span></h3><p>{{ segments.filter(s=>s.ready).length }} / {{ segments.length }} 段可制作。</p><p v-if="preflight.missing.some(m=>m.code==='VIDEO_PROMPT_EXPANSION_REQUIRED')" class="inline-error">部分视频提示词尚未展开或已过期，请返回分镜页面处理。</p><details v-if="preflight.missing?.length"><summary>尚缺 {{ preflightSummary.references }} 项参考图 · 另 {{ preflightSummary.other }} 项问题</summary><div class="video-issue-list"><div v-for="(m,i) in groupedIssues" :key="i"><strong v-if="m.asset_id || m.speaker_ref" :title="m.asset_id || m.speaker_ref">{{ issueAsset(m.asset_id || m.speaker_ref) }}</strong><span :title="m.segment_ids.join('、')">{{ issueSegments(m) }}</span><span>{{ m.message }}</span></div></div></details></div>
 <p v-if="!episode" class="subtle">完成制作稿和分镜后可选集。</p>
 </section>
 <section class="panel episode-review">
 <details class="episode-navigation" open><summary>选择集数（已选 {{ selectedEpisodes.length }} / {{ episodes.length }}）</summary><div class="actions left"><button :disabled="submitting" @click="selectedEpisodes=episodes.map(e=>e.id)">全选</button><button :disabled="submitting||!selectedEpisodes.length" @click="selectedEpisodes=[]">清空</button><button class="primary" :disabled="locked||!selectedEpisodes.length" @click="generateSelectedEpisodes">生成所选集数（{{ selectedEpisodes.length }} 集）</button><label class="batch-device">去字幕
    <select aria-label="逐集去字幕设备" :value="subtitlePanel?.device||'cpu'" :disabled="!subtitlePanel||subtitlePanel.submitting" @change="changeSubDevice">
      <option value="cpu">CPU</option><option value="cuda">GPU</option><option value="auto">GPU 优先</option>
    </select>
  </label>
  <button type="button" class="ghost episode-clean" :disabled="!selectedEpisodes.length||submitting||!subtitlePanel||subtitlePanel.submitting" @click="subtitlePanel?.submitBatch(selectedEpisodes)">逐集去字幕（{{ selectedEpisodes.length }} 集）</button>
  <span v-if="episodeBatchProgress">{{ episodeBatchProgress }}</span></div><div class="episode-list"><div v-for="e in episodes" :key="e.id" class="episode-choice" :class="{selected:e.id===episode}"><label><input v-model="selectedEpisodes" type="checkbox"  :value="e.id" :disabled="submitting"><strong>{{ e.id }}</strong><span>{{ episodeLabel(e.id) }}</span></label><div class="episode-progress"><small class="subtitle-episode-state" v-if="subtitlePanel?.lastByEpisode[e.id]">去字幕 · {{ subtitlePanel.lastByEpisode[e.id] }}</small><template v-if="episodeProgress[e.id]"><small>已保存 {{ episodeProgress[e.id].finished }}/{{ episodeProgress[e.id].total }} 段 · 已确定 {{ episodeProgress[e.id].approved }}</small><small v-if="episodeProgress[e.id].refsMissing || episodeProgress[e.id].otherMissing" class="inline-error">{{[episodeProgress[e.id].refsMissing && '缺参考图',episodeProgress[e.id].otherMissing && '其他前置缺项'].filter(Boolean).join(' · ')}}</small></template><small v-else>进度待读取</small></div><span v-if="e.id===episode" class="chip good" aria-current="true">当前集</span><button v-else :disabled="submitting||anyDirty||busy" @click="chooseEpisode(e.id)">查看</button></div></div></details>
 <details open><summary class="episode-summary"><strong>{{ episodeLabel(episode) }} · {{ episode }}</strong><span>已生成 {{ finishedCount }}/{{ segments.length }} · 已确定 {{ approvedCount }}/{{ segments.length }}</span><progress :max="segments.length||1" :value="finishedCount"></progress></summary>
 <div class="actions left"><button class="ghost" :disabled="!segments.some(s=>s.ready)||submitting" @click="selected=segments.filter(s=>s.ready&&!segmentBusy(s.segment_id)&&!unconfirmedSegment(s.segment_id)).map(s=>s.segment_id)">勾选可制作段</button><button class="ghost" :disabled="!selected.length" @click="selected=[]">清空</button><button class="primary" :disabled="locked||!selectedReady" @click="generate">视频入队（{{ selected.length }} 段）</button></div>
 <p v-if="loading&&!preflight">正在读取本集视频…</p><p v-else-if="!segments.length">本集尚无分镜片段。</p>
 <details v-for="s in segments" :key="s.segment_id" class="segment-review" @toggle="loadPreviewMetadata(segmentResult(s.segment_id),$event)"><summary class="segment-summary"><strong>{{ s.segment_id }}</strong><span>{{ s.duration||10 }} 秒</span><span v-if="recoveredCandidates(s.segment_id).length">找回候选 {{ recoveredCandidates(s.segment_id).length }} 个</span><span class="chip" :class="segmentResult(s.segment_id)?.approved?'good':''">{{ segmentJob(s.segment_id)?.worker_disconnected?'失联待核对':segmentJob(s.segment_id)?.stage==='waiting_local_runtime'?'等待服务恢复':segmentBusy(s.segment_id)?mediaStatus(segmentJob(s.segment_id)?.status):segmentResult(s.segment_id)?.approved?'已确定':segmentResult(s.segment_id)&&!segmentResult(s.segment_id)?.stale?'待预览确认':segmentJob(s.segment_id)?mediaStatus(segmentJob(s.segment_id).status):s.ready?'待生成':'缺少前置项' }}</span><span>{{ segmentJob(s.segment_id)?.status==='RUNNING'?videoStage(segmentJob(s.segment_id)):'' }}</span></summary>
 <div v-if="recoveredCandidates(s.segment_id).length" class="recovered-videos">
  <h3>找回的候选视频（{{ recoveredCandidates(s.segment_id).length }}）</h3>
  <div v-for="(candidate,index) in recoveredCandidates(s.segment_id)" :key="recoveredCandidateId(candidate)" class="actions left">
   <strong>找回版本 {{ index+1 }}</strong>
   <button class="ghost" @click="enlargedVideo=candidate">预览找回版本</button>
   <a :href="mediaUrl(candidate)" :download="episode+'-'+s.segment_id+'-找回-'+recoveredCandidateId(candidate)+'.mp4'">下载找回版本</a>
  </div>
 </div>
 <div class="review-content"><div class="review-video"><video v-if="mediaUrl(segmentResult(s.segment_id)||{})" :src="mediaUrl(segmentResult(s.segment_id)||{})" :style="videoFrame(segmentResult(s.segment_id)||{})" @loadedmetadata="readVideoDimensions(segmentResult(s.segment_id)||{},$event)" controls preload="none" playsinline></video><p v-else>暂无可播放视频。</p></div>
 <div class="review-actions"><h3>本段成片审核</h3><p v-if="segmentResult(s.segment_id)?.stale" class="inline-error">资料已变化，当前视频为历史结果，请重新生成。</p><p v-if="segmentJob(s.segment_id)?.error" class="inline-error">{{ mediaError(segmentJob(s.segment_id).error) }}</p><p v-if="s.missing?.length" class="inline-error">{{ s.missing.map((m:any)=>m.message).join('；') }}</p><div class="actions left"><button v-if="mediaUrl(segmentResult(s.segment_id)||{})" @click="enlargedVideo=segmentResult(s.segment_id)||null">放大预览</button><a v-if="mediaUrl(segmentResult(s.segment_id)||{})" :href="mediaUrl(segmentResult(s.segment_id)||{})" :download="episode+'-'+s.segment_id+'.mp4'">下载本段</a><button v-if="mediaUrl(segmentResult(s.segment_id)||{})" type="button" class="ghost" @click="subtitlePanel?.submit(mediaUrl(segmentResult(s.segment_id)||{}))">本段去字幕</button><button class="ghost" @click="openPrompt(s.segment_id)">查看／修改当前提示词</button><button class="ghost" @click="openStoryboard(s.segment_id)">查看本段分镜</button><button v-if="segmentResult(s.segment_id)?.job_id||segmentJob(s.segment_id)?.id" class="ghost" @click="openSubmission(s.segment_id,segmentResult(s.segment_id)?.job_id||segmentJob(s.segment_id)?.id)">查看任务提交</button><button v-if="unconfirmedSegment(s.segment_id)?.provider_request_id" class="ghost" :disabled="locked||segmentBusy(s.segment_id)" @click="queryOriginal(unconfirmedSegment(s.segment_id))">查询原任务</button><button class="ghost" :disabled="locked||segmentBusy(s.segment_id)||Boolean(unconfirmedSegment(s.segment_id))||!s.ready" @click="regenerateSegment(s.segment_id)">{{ mediaUrl(segmentResult(s.segment_id)||{})?'再生一次':'生成本段' }}</button><button class="primary" :disabled="locked||approvingAll||!segmentResult(s.segment_id)||segmentResult(s.segment_id)?.stale||segmentResult(s.segment_id)?.approved" @click="approveSegment(segmentResult(s.segment_id)!)">{{ segmentResult(s.segment_id)?.approved?'已确定本段':'确定本段' }}</button></div>
 <label><input type="checkbox" :checked="selected.includes(s.segment_id)" :disabled="!s.ready||segmentBusy(s.segment_id)||Boolean(unconfirmedSegment(s.segment_id))||submitting" @change="toggle(s.segment_id)"> 加入批量选择</label><p v-if="s.reference_audit && !s.reference_audit.items?.length && s.reference_audit.status==='unknown'" class="inline-error">引用检查：未知。{{ s.reference_audit.message||'无法确认引用状态。' }}</p><details v-if="s.reference_audit?.items?.length" class="reference-audit"><summary>分镜引用对照（{{ s.reference_audit.items.length }} 项）</summary><p v-if="s.reference_audit.candidate_count!==undefined || s.reference_audit.selected_count!==undefined" class="subtle">候选 {{ s.reference_audit.candidate_count??0 }} 张 · 已选 {{ s.reference_audit.selected_count??0 }} 张</p><p v-if="s.reference_audit.message" class="subtle">{{ s.reference_audit.message }}</p><div v-for="(item,i) in s.reference_audit.items" :key="item.shot_id+'-'+item.type+'-'+i" class="reference-audit-row"><strong>{{ item.shot_id||s.segment_id }} · {{ auditType(item.type) }}</strong><span>{{ auditStatus(item.status) }}</span><p v-if="item.source_name||item.resolved_name"><small>分镜要求：{{ item.source_name||item.source_ref||'未提供' }}<template v-if="item.resolved_name && item.status==='图片'"> → 已选图片：{{ item.resolved_name }}</template></small></p><details v-if="item.source_ref||item.resolved_ref"><summary>查看引用编号</summary><small>原引用：{{ item.source_ref||'未提供' }}<template v-if="item.resolved_ref && item.status==='图片'"> · 已选图片引用：{{ item.resolved_ref }}</template></small></details><small v-if="item.message">{{ item.message }}</small></div></details><details v-if="s.references?.length"><summary>当前参考图片（{{ s.references.length }}）</summary><div class="segment-references"><div v-for="(r,i) in s.references" :key="r.id||i"><img v-if="r.url" :src="cardImage(r)" :alt="r.asset_name||r.asset_id" loading="lazy"><small>{{ r.asset_name||r.asset_id }}</small></div></div></details></div></div></details>
 </details>
 <div v-if="storyboardSegment" class="prompt-backdrop" @click.self="closeStoryboard" @keydown.esc.stop="closeStoryboard">
  <section class="prompt-modal" role="dialog" aria-modal="true" aria-labelledby="segment-storyboard-title">
   <div class="panel-head"><h3 id="segment-storyboard-title">{{ episodeLabel(episode) }} · {{ storyboardSegment }} 分镜</h3><button ref="storyboardClose" class="ghost" @click="closeStoryboard">关闭</button></div>
   <p v-if="storyboardError" class="inline-error" role="alert">{{ storyboardError }}</p>
   <p v-else-if="!storyboardView" role="status">正在读取本段分镜…</p>
   <article v-for="(shot,index) in storyboardView?.shots || []" :key="index" class="storyboard-shot">
    <h4>镜头 {{ index+1 }} · {{ shot.start }}–{{ shot.end }} 秒<span v-if="shot.shot_scale"> · {{ shot.shot_scale }}</span></h4>
    <small v-if="shot.scene_ref">场景 {{ shot.scene_ref }}</small>
    <p v-if="shot.director_plan">{{ shot.director_plan }}</p>
    <p v-if="shot.description && shot.description!==shot.director_plan">{{ shot.description }}</p>
    <ul v-if="storyboardView?.dialogue[index]?.length" aria-label="本镜对白">
     <li v-for="(line,k) in storyboardView.dialogue[index]" :key="k">
      <strong>{{ line.speaker||line.speaker_name||line.speaker_ref||'对白' }}</strong>
      <small v-if="typeof line.start==='number'"> {{ line.start }}–{{ line.end }} 秒</small>
      <p>{{ line.text||line.spoken_text||line.turn_ref }}</p>
     </li>
    </ul>
   </article>
  </section>
 </div>
 <div v-if="submissionDialog" class="prompt-backdrop" @click.self="submissionDialog=false"><section class="prompt-modal" role="dialog" aria-modal="true" aria-label="任务提交快照">
  <div class="panel-head"><h3>任务提交快照</h3><button class="ghost" @click="submissionDialog=false">关闭</button></div>
  <p v-if="submissionError" class="inline-error">{{ submissionError }}</p><p v-else-if="!submissionData">读取中…</p>
  <template v-else>
   <p>{{ submissionData.segment_id }} · {{ submissionData.dispatch_started_at ? (submissionData.physical_dispatch ? '已开始提交至模型' : '已执行本地模拟') : '已保存快照 · 尚无发送记录' }}<template v-if="submissionData.compiler_version"> · {{ submissionData.compiler_version }}</template></p>
   <p v-if="submissionData.tail_frame_pending">上一段尾帧将在开始生成时确认。</p>
   <p v-if="submissionData.first_frame_source_segment">首帧引导来自 {{ submissionData.first_frame_source_segment }} 的尾帧</p>
   <div v-if="submissionData.speaker_accents?.length" class="actions left" aria-label="提交角色口音">
    <span v-for="voice in submissionData.speaker_accents" :key="voice.speaker_ref" class="chip">{{ voice.name }} · {{ voice.label }}</span>
   </div>
   <pre>{{ submissionData.prompt || '历史任务未保留提示词。' }}</pre>
   <details v-if="submissionData.references?.length" open><summary>本任务参考图（{{ submissionData.references.length }} 张）</summary><div class="segment-references"><div v-for="r in submissionData.references" :key="r.picture_number"><img :src="cardImage(r)" :alt="r.asset_name||r.asset_id" loading="lazy"><small>{{ r.picture_number }} · {{ r.asset_name||r.asset_id }}</small></div></div></details>
  </template>
 </section></div>
 <div v-if="enlargedVideo" class="prompt-backdrop" @click.self="enlargedVideo=null"><section class="prompt-modal preview-modal" role="dialog" aria-modal="true" aria-label="放大预览"><div class="panel-head"><h3>视频预览</h3><button @click="enlargedVideo=null">关闭</button></div><video class="large-video" :src="mediaUrl(enlargedVideo)" :style="videoFrame(enlargedVideo)" @loadedmetadata="readVideoDimensions(enlargedVideo,$event)" controls autoplay playsinline></video></section></div>
 <div v-if="promptDialog" class="prompt-backdrop" @click.self="promptDialog=false"><section class="prompt-modal" role="dialog" aria-modal="true" aria-label="视频提示词"><div class="panel-head"><h3>{{ promptSegment }} · 视频提示词</h3><button class="ghost" @click="promptDialog=false">关闭</button></div><p v-if="promptError" class="inline-error">{{ promptError }}</p><p v-if="promptData?.stale" class="inline-error">分镜或参考资料已变化，旧修改未使用；请对照后重新保存。</p><details v-if="promptData?.stale && promptData.saved_prompt"><summary>查看先前修改</summary><pre>{{ promptData.saved_prompt }}</pre></details><details v-if="promptData"><summary>查看当前提交预览</summary><p v-if="promptData.tail_frame_pending">生成时确认上一段尾帧，详情见任务提交快照。</p><pre>{{ promptData.effective_prompt }}</pre></details><textarea v-if="promptData" v-model="promptText" rows="20" aria-label="视频提示词内容"></textarea><div class="actions"><button class="ghost" :disabled="!promptData||promptBusy" @click="promptText=promptData?.generated_prompt||''">恢复自动内容</button><button class="primary" :disabled="!promptData||promptBusy||!promptText.trim()" @click="savePrompt">{{ promptBusy?'保存中…':'保存' }}</button></div></section></div>
 </section>
 <section class="panel"><div class="panel-head"><div><h3>整集视频合并与导出</h3></div><ExportVariantPicker v-model="exportVariant" :disabled="exportTracking||exportSubmitting" /><button class="primary" :disabled="locked||!exportReady||exporting||active" @click="mergeEpisode">{{ exporting?'正在合并…':'合并当前集视频' }}</button></div>
 <p v-if="loading && !preflight" class="subtle">正在读取导出状态…</p><p v-else-if="preflight && !segments.length" class="subtle">请先完成本集分镜。</p><p v-else-if="preflight && exportIssues.length" class="inline-error">{{ exportIssues.map(m=>(m.segment_id?m.segment_id+'：':'')+m.message).join('；') }}。补齐后可合并。</p><p v-else-if="preflight" class="subtle">全部 {{ segments.length }} 段已完成，可按顺序合并。</p>
 <p v-if="!exports.length" class="subtle">暂无整集导出结果。</p><article v-for="(v,i) in exports" :key="v.job_id||v.id||i" class="video-result export-result"><div class="panel-head"><strong>{{ episodeLabel(episode) }} · 整集合并（原片预览）</strong><span class="chip">{{ v.worker_disconnected?'失联待核对':mediaStatus(v.status) }}</span></div><video v-if="mediaUrl(v)" class="export-video" :src="mediaUrl(v)" :style="videoFrame(v)" @loadedmetadata="readVideoDimensions(v,$event)" controls preload="metadata" playsinline></video><p v-if="v.stale" class="inline-error">制作资料已变化，此导出保留为历史结果。</p><p v-if="v.error" class="inline-error">{{ mediaError(v.error) }}</p><div class="actions left"><a v-if="mediaUrl(v)" :href="episodeDownload(project.id,v.job_id||v.id,exportVariant)" download>{{exportVariant==='original'?'下载整集原片':'下载整集视频（去字幕优先）'}}</a><button v-if="mediaUrl(v)&&v.status==='SUCCEEDED'" type="button" class="ghost" @click="subtitlePanel?.submit(mediaUrl(v))">整集去字幕</button><small>任务 {{ v.job_id || v.id }}</small></div></article>
 </section>
 </template>
</template>
<style scoped>
.export-variant,.export-row{display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;margin:10px 0}
.export-variant .subtle{line-height:1.55;margin:0}
.export-row{overflow-wrap:anywhere;font-size:14px}
.export-row .fallback{color:#eeb760}
.video-toolbar{display:flex;gap:14px;align-items:center;flex-wrap:wrap}.video-toolbar label{display:flex;align-items:center;gap:12px;margin:0}.video-toolbar select{min-width:240px;width:auto;margin:0}.fixture-banner{display:flex;flex-direction:column;gap:6px;padding:14px 16px;border:1px solid #bf9846;background:#44381c;border-radius:9px;color:#ffe09a;margin:14px 0;line-height:1.5}.media-notice{color:#dbe893}.video-preflight{margin-top:20px}.video-issue-list{background:transparent;box-shadow:none;display:grid;gap:0;margin-top:8px}.video-issue-list>div{background:transparent;box-shadow:none;display:flex;gap:6px;align-items:baseline;flex-wrap:wrap;padding:4px 0;line-height:1.4;border-bottom:1px solid #dfe3e8}.video-issue-list span,.video-issue-list small,.video-issue-list strong{overflow-wrap:anywhere}.segment-row{padding:16px 0;border-top:1px solid #3d4731}.segment-row>label{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0}.segment-row input{width:auto;margin:0}.segment-references{display:flex;gap:9px;overflow:auto;margin-top:10px}.segment-references>div{width:130px;flex:none}.segment-references img{width:100%;aspect-ratio:16/9;object-fit:contain;background:#151910;border-radius:5px}.segment-references small{display:block;overflow-wrap:anywhere}.job-row strong{margin-right:10px}.video-results{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin-top:18px}.video-result{padding:14px;background:#171c13;border:1px solid #414b35;border-radius:9px;min-width:0;overflow-wrap:anywhere}.export-result{margin-top:12px}.video-result a{color:#e0e895}.video-result video{width:100%;aspect-ratio:16/9;background:#0f120c}.fixture-caption{color:#efd38b!important;font-size:12px}@media(max-width:600px){.video-toolbar label{width:100%;flex-direction:column;align-items:stretch}.video-toolbar select{min-width:0;width:100%}.video-results{grid-template-columns:1fr}}
</style>




<style scoped>.prompt-backdrop{position:fixed;inset:0;background:#0008;display:flex;align-items:center;justify-content:center;z-index:1000;padding:20px}.prompt-modal{width:min(1000px,96vw);max-height:90vh;overflow:auto;background:#f3f5f2;color:#25343c;border-radius:12px;padding:22px}.prompt-modal textarea{width:100%;min-height:360px;resize:vertical}.prompt-modal pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>

<style scoped>
.episode-summary,.segment-summary{display:flex;align-items:center;gap:16px;flex-wrap:wrap;cursor:pointer;padding:14px 4px}
.episode-summary progress{flex:1;min-width:140px}
.segment-review{border-top:1px solid #d7e0db}
.segment-summary .chip{margin-left:auto}
.review-content{display:grid;grid-template-columns:minmax(0,max-content) minmax(0,1fr);align-items:start;gap:20px;padding:12px 4px 20px}
.review-video,.review-actions{min-width:0}
.review-video video,.video-result .export-video,.large-video{
 display:block;max-width:100%;height:auto;aspect-ratio:var(--video-ratio);object-fit:contain;background:#202522
}
.review-video video{width:min(44vw,620px,calc(var(--video-ratio) * min(72vh,760px)))}
.video-result .export-video{width:min(100%,620px,calc(var(--video-ratio) * min(72vh,760px)))}
.review-actions label{display:flex;align-items:center;gap:8px}
.review-actions input{width:auto}
.recovered-videos{padding:12px 4px;border-bottom:1px solid #d7e0db}
.recovered-videos h3{margin:0 0 8px}
.prompt-modal.preview-modal{width:max-content;max-width:100%}
.storyboard-shot{padding:12px 0}
.storyboard-shot+.storyboard-shot{border-top:1px solid #d7e0db}
.storyboard-shot h4{margin:0 0 6px}
.storyboard-shot p{white-space:pre-wrap;overflow-wrap:anywhere}
.storyboard-shot li p{margin:4px 0 8px}
.large-video{width:min(calc(100vw - 84px),1120px,calc(var(--video-ratio) * 75vh));margin-inline:auto}
@media(max-width:850px){
 .review-content{grid-template-columns:minmax(0,1fr)}
 .review-video video{width:min(100%,620px,calc(var(--video-ratio) * min(72vh,760px)))}
}
</style>

<style scoped>.episode-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:8px;margin:12px 0}.episode-list button{display:flex;gap:8px;align-items:center;text-align:left}.episode-list button.selected{border-color:#258beb;background:#e8f3fa}.episode-list span{flex:1}.episode-list small{white-space:nowrap}</style>

<style scoped>.episode-list{max-height:310px;overflow:auto}.episode-choice{display:flex;align-items:center;gap:6px;padding:8px;border:1px solid #dce4e3;border-radius:8px}.episode-choice.selected{border-color:#258beb;background:#e8f3fa}.episode-choice label{display:flex;align-items:center;gap:7px;flex:1;min-width:0;margin:0}.episode-choice label span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.episode-choice input{width:auto;margin:0}.episode-choice button{white-space:nowrap;padding:6px}</style>

<style scoped>.episode-choice{flex-wrap:wrap}.episode-progress{order:3;width:100%;display:flex;flex-direction:column;gap:3px;color:#52615c}.episode-progress small{white-space:normal}</style>






<style scoped>
.episode-navigation .actions.left{flex-wrap:wrap;align-items:center;gap:8px}
.batch-device{display:inline-flex;flex-flow:row nowrap;align-items:center;gap:8px;white-space:nowrap;margin:0;font-size:14px}
.batch-device select{width:auto;margin:0;min-height:36px;min-width:112px}
.episode-navigation button.episode-clean{border-color:#33916c;color:#0c6044;background:#e9f7f1}
.episode-navigation button.episode-clean:not(:disabled):hover{background:#d5eee3}
.episode-navigation button.episode-clean:disabled{opacity:.58}
.subtitle-episode-state{color:#195a46;font-weight:600}
</style>
