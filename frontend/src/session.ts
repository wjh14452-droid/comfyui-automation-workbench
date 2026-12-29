import { useProjectAgent } from './projectAgent';
import {assetCaption,groupReference,libraryVisible,orderCharacterOutfits} from './library-policy';
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { api } from './api';
import { createFlowRouter } from './router';
export type Obj = Record<string, any>;
export function useFlowSession() {


function plainClone<T>(value:T):T { return JSON.parse(JSON.stringify(value)); }
const boot = ref<Obj>({projects:[], implementation:[], integration_steps:[]});
const project = ref<Obj|null>(null), episode = ref('');
const initializing=ref(true), startupFailed=ref(false), workspaceLoading=ref(false), workspaceError=ref('');
let workspaceRead=0;
const source = ref(''), draft = ref(''), assetsText = ref(''), relations = ref<Obj>({episodes:{}}), relationJson = ref('');
const dirty = ref({source:false,draft:false,assets:false,relations:false});
const storyboardEdit=ref<Obj|null>(null);
const stylePending=ref(false);
const anyDirty = computed(() => stylePending.value || Object.values(dirty.value).some(Boolean) || assetPending.value || relationPending.value || formDirty.value || promptDirty.value || !!storyboardEdit.value?.dirty);
const busy = ref(false), notice = ref(''), error = ref(''), conflict = ref(false), dialog = ref('');
const newExportDirectory=ref('');
const newName = ref(''), newText = ref(''), newDialogueLanguage = ref('zh'), newSourceKind = ref<'raw'|'production_draft'>('raw'), inputMode = ref('paste'), newFile = ref<File|null>(null);
const pending = ref<(()=>void)|null>(null), jobDetails = ref<Obj>({}), currentJob = ref<Obj|null>(null);
const editAsset = ref(-1), assetError = ref(''), relationError = ref(''), assetPending = ref(false), relationPending = ref(false);
const assetSearch=ref(''), assetFilter=ref('ALL'), selectedAssetId=ref(''), batchAssets=ref<string[]>([]), assetForm=ref<Obj|null>(null), definitionForm=ref<Obj>({}), formDirty=ref(false), formError=ref(''), definitionWasString=ref(false), promptDirty=ref(false), promptText=ref('');
const productionTab=ref('production-script');
const showAdvanced = ref(false), showSource = ref(false), showDraft = ref(false);
let pollTimer: ReturnType<typeof setTimeout>|undefined;
let generation=0,bootstrapReadVersion=0;const reads=new Set<AbortController>();
function resetReads(){generation++;workspaceRead++;workspaceLoading.value=false;workspaceError.value='';if(pollTimer)clearTimeout(pollTimer);pollTimer=undefined;for(const c of reads)c.abort();reads.clear();currentJob.value=null;jobDetails.value={};}
function live(g:number){return generation===g;}
async function read(path:string,g:number){const c=new AbortController();reads.add(c);try{const value=await api(path,{signal:c.signal});if(!live(g))throw new DOMException('工作区已切换','AbortError');return value;}finally{reads.delete(c);}}

const requestIds:Record<string,string>={};
const {page,navGroups,readRoute,navigate}=createFlowRouter();
const jobFilter=ref('ALL');
const filteredJobs=computed(()=>jobList.value.filter((j:Obj)=>jobFilter.value==='ALL' || j.kind===jobFilter.value));

const episodes = computed(()=> project.value?.episodes || []);
const activeRelation = computed(()=> relations.value.episodes?.[episode.value] || {scenes:[],unresolved:[]});
const activeStoryboard = computed(()=> project.value?.storyboards?.[episode.value]);
const jobList = computed(()=> project.value?.jobs || []);
const pendingJobs = computed(()=> jobList.value.some((j:Obj)=> ['QUEUED','RUNNING'].includes(j.status)) || (currentJob.value && ['QUEUED','RUNNING'].includes(currentJob.value.status)));
const profile = computed(()=> boot.value.profile || {});
const domainFake=ref<boolean|null>(null);
const isOffline=computed(()=>domainFake.value===true);
const needsRelationBinding = computed(()=>Boolean(project.value?.draft?.confirmed && Array.isArray(project.value?.assets) && project.value.assets.length && Object.values(relations.value.episodes || {}).some((r:any)=>Array.isArray(r?.scenes)&&r.scenes.length) && project.value?.validation?.issues?.some((issue:Obj)=>issue.code==='RELATIONSHIP_VERSION')));

function stepReady(id:string) { const step=(project.value?.steps || []).find((s:Obj)=>s.id===id); return !!step?.ready; }
function missing(id:string) { if(stepReady(id)) return '';  if(id==='arrange') return '请先导入或填写原始剧本。'; if(id==='confirm') return '请先生成或填写制作稿。'; if(id==='plan' || id==='check') return '请先确认制作稿。'; if(id==='storyboard') return '请先完成技术检查并补齐缺项。'; return '请先完成前置步骤。'; }
function episodeLabel(id:string) { const e=episodes.value.find((x:Obj)=>x.id===id); return e?.title || (id?.match(/^EP(\d+)$/) ? `第 ${Number(id.slice(2))} 集` : id || ''); }
function label(s:string) { return ({SUCCEEDED:'成功',FAILED:'失败',UNKNOWN:'状态未知',NEEDS_USER_ACTION:'需要处理',CANCELLED:'已取消',QUEUED:'排队中',RUNNING:'运行中',ready:'已就绪',available:'可编辑',done:'已完成',completed:'已完成',pending:'待完成',blocked:'待处理',warning:'需注意',error:'缺项',implemented:'已实现',implemented_unverified_live:'已实现，待真实验收',not_integrated:'未接入',technical_format_passed_no_semantic_audit:'技术格式通过，尚未做内容审阅',manual_technical_format_passed_no_semantic_audit:'人工修订/本地恢复，技术格式通过，尚未做内容审阅',storyboard_edit:'分镜人工修订（0 API）',storyboard_recovery:'分镜本地恢复（0 API）',historical_not_passed:'历史测试未通过',input_correction:'输入修订',arrange:'整理制作稿',source_polish:'原稿核对与润色',dialogue_translate:'补齐目标语言对白',dialogue_review:'对白独立复核',dialogue_repair:'对白范围修正',plan_catalog:'全剧资产目录规划',plan_prop_evidence:'道具事实整理',plan_props:'全剧关键道具排序',plan_rel_batch:'场次关系批次',draft_staged:'制作稿结果已暂存',planning_staged:'已暂存，等待后续批次',planning_partial:'规划已保存，待补缺',expansion_partial:'部分展开完成',expansion_complete_with_notes:'已完成 · 有提示',retained_historical:'结果已返回，未应用',provider:'正在接收模型结果',response_format:'结果格式检查',queued:'等待处理',unknown:'结果待确认',failed:'处理失败',failed_before_dispatch:'发送前失败',plan:'资产与场次关系规划',plan_assembly:'规划技术装配（未调用API）',storyboard:'整集分镜计划',restricted_rewrite:'受限内容表达调整',video_prompts:'展开视频提示词',media_image:'资产图片生成',media_video:'分镜视频生成',media_export:'整集视频导出',media_poll:'查询原媒体任务（不重新生成）',asset_prompts:'资产图片提示词',missing:'缺少',current:'已就绪',stale:'输入变化需重新生成',CHARACTER:'人物',LOOK:'造型',LOCATION:'地点',PROP:'道具',GROUP:'群体',VOICE:'声音'} as Obj)[s] || s || '待处理'; }

function report(e:any) { if(e?.name==='AbortError')return; error.value=e?.message || String(e); conflict.value=e?.status===409 || /version|版本|conflict/i.test((e?.code||'')+' '+error.value); }
function clearMessages() { error.value=''; notice.value=''; conflict.value=false; }
function loadEditors(p:Obj) { stylePending.value=false; storyboardEdit.value=null;source.value=p.source?.text || ''; draft.value=p.draft?.text || ''; assetsText.value=JSON.stringify(p.assets || [],null,2); relations.value=plainClone(p.relationships || {episodes:{}}); relations.value.episodes ||= {}; dirty.value={source:false,draft:false,assets:false,relations:false}; assetError.value=''; relationError.value=''; assetPending.value=false; relationPending.value=false; editAsset.value=-1; formDirty.value=false; promptDirty.value=false; selectedAssetId.value=''; assetForm.value=null; batchAssets.value=[]; syncRelationJson(); }
function syncRelationJson() { relationJson.value=JSON.stringify(relations.value.episodes?.[episode.value] || {scenes:[],unresolved:[]},null,2); }
const agent=useProjectAgent();
function adopt(p:Obj, reset=true) { project.value=p; try{if(p.id)localStorage.setItem('r52-selected-project',p.id);}catch{} if (!episode.value || !(p.episodes || []).some((e:Obj)=>e.id===episode.value)) episode.value=p.episodes?.[0]?.id || ''; if(reset) loadEditors(p); }
async function refreshBootstrap(g=generation) { const revision=++bootstrapReadVersion;try {const b=await read('/bootstrap',g);if(live(g)&&revision===bootstrapReadVersion)boot.value=b;}catch(e){if(live(g)&&revision===bootstrapReadVersion)throw e;} }
const productionPage=()=>page.value==='剧本流程';
function workspacePath(id:string,eid?:string) {
 return '/projects/'+encodeURIComponent(id)+'/workspace'+(eid===undefined?'':'/'+encodeURIComponent(eid||'current')+'/overview');
}
function visiblePath(id:string) {
 return workspacePath(id,productionPage()?(project.value?.id===id?episode.value:''):undefined);
}
async function openProject(id:string,enterProduction=false) {
 resetReads();const g=generation;clearMessages();busy.value=true;
 try {
  const path=enterProduction?workspacePath(id,''):visiblePath(id);
  const p=await read(path,g);if(!live(g))return false;
  if(enterProduction || project.value?.id!==id)episode.value=p.workspace_episode||p.episodes?.[0]?.id||'';
  adopt(p);resumePolling(p);return true;
 } catch(e) {if(live(g))report(e);return false;}
 finally {if(live(g))busy.value=false;}
}
const workspaceReady=computed(()=>!project.value ||
 project.value.workspace_detail===undefined ||
 (project.value.workspace_detail && (project.value.workspace_episode||'')===episode.value));
async function loadProduction() {
 const p=project.value;if(!p || !productionPage() || workspaceReady.value || busy.value)return;
 const g=generation,eid=episode.value,n=++workspaceRead;
 workspaceLoading.value=true;workspaceError.value='';
 try {
  const value=await read(workspacePath(p.id,eid),g);
  if(n!==workspaceRead || !live(g) || !productionPage() || project.value?.id!==p.id || episode.value!==eid)return;
  if(value.version>=project.value.version){adopt(value);resumePolling(value);}
 }catch(e:any){if(n===workspaceRead&&live(g)&&e?.name!=='AbortError')workspaceError.value=e.message||'读取剧本流程失败。';}
 finally{if(n===workspaceRead)workspaceLoading.value=false;}
}
watch([page,episode,busy,()=>project.value?.id],()=>void loadProduction());
async function syncWorkspace(minVersion?:number) {
 const p=project.value;if(!p || anyDirty.value || busy.value || (minVersion!==undefined && p.version>=minVersion))return;
 const g=generation,path=visiblePath(p.id),n=++workspaceRead;
 try {
  const value=await read(path,g);
  if(n===workspaceRead && live(g) && project.value?.id===p.id && path===visiblePath(p.id) &&
    !anyDirty.value && !busy.value && value.version>=project.value.version){adopt(value);resumePolling(value);}
 }catch(e){if(n===workspaceRead&&live(g))report(e);}
 finally{if(n===workspaceRead)workspaceLoading.value=false;}
}
function guarded(action:()=>void) { if (anyDirty.value) { pending.value=()=>{ if(project.value) loadEditors(project.value); action(); }; dialog.value='discard'; } else action(); }
function proceedDiscard() { const f=pending.value; pending.value=null; dialog.value=''; if(f) f(); }
function chooseProject(id:string) { if(id===project.value?.id) return; guarded(()=>void openProject(id)); }
function enterProject(id:string) {if(id===project.value?.id){navigate('剧本流程');return;}guarded(()=>{void openProject(id,true).then(opened=>{if(opened&&project.value?.id===id)navigate('剧本流程');});});}
function chooseEpisode(id:string) { if(id===episode.value) return; guarded(()=>{ episode.value=id; if(project.value) loadEditors(project.value); }); }
function mark(k:'source'|'draft'|'assets'|'relations') { dirty.value[k]=true; }
async function save(k:'source'|'draft'|'assets'|'relations') {
 if(!project.value) return; const g=generation; clearMessages(); if ((k==='assets' && assetPending.value) || (k==='relations' && relationPending.value)) { error.value='请先应用编辑器中的内容，或取消编辑。'; return; } let value:any;
 try { if(k==='assets') { value=JSON.parse(assetsText.value); if(!Array.isArray(value)) throw Error('资产内容必须是 JSON 数组。'); assetError.value=''; } else value=k==='source'?source.value:k==='draft'?draft.value:relations.value; }
 catch(e:any) { if(k==='assets') assetError.value=e.message; else relationError.value=e.message; return; }
 const key=({source:'source_text',draft:'draft_text',assets:'assets',relations:'relationships'} as Obj)[k];
 busy.value=true; try { const p=await api('/projects/'+encodeURIComponent(project.value.id),{method:'PATCH',body:JSON.stringify({expected_version:project.value.version,[key]:value})});
 // Preserve any other unsaved editors while accepting the new version.
 if(!live(g))return; project.value=p; dirty.value[k]=false; if(k==='source') source.value=p.source?.text||''; if(k==='draft') draft.value=p.draft?.text||''; if(k==='assets') assetsText.value=JSON.stringify(p.assets||[],null,2); if(k==='relations') {relations.value=plainClone(p.relationships||{episodes:{}}); syncRelationJson();} notice.value='已保存，项目版本 '+p.version; await refreshBootstrap();
 } catch(e) { if(live(g))report(e); } finally { if(live(g))busy.value=false; }
}
async function doAction(action:'confirm'|'check', ep?:string, fromSource=false) { if(!project.value) return; const g=generation; if(!fromSource&&!stepReady(action)) {error.value=missing(action);return;} if(anyDirty.value) { error.value='请先保存所有修改，再继续。'; return; } clearMessages(); busy.value=true; try { const data=await api('/projects/'+encodeURIComponent(project.value.id)+'/'+action,{method:'POST',body:JSON.stringify({expected_version:project.value.version,...(ep?{episode_id:ep}:{}),...(action==='check'?{validation_only:true}:fromSource?{from_source:true}:{})})}); if(!live(g))return; if(action==='check')project.value!.validation=data.validation;else adopt(data); notice.value=action==='confirm'?'制作稿已确认。':'离线技术检查已完成。'; } catch(e) {if(live(g))report(e);} finally {if(live(g))busy.value=false;} }
async function launch(kind:string) { if(!project.value || busy.value || pendingJobs.value) return; if(domainFake.value===null){error.value='执行模式尚未确认，请稍后重试。';return;} const g=generation; if(!stepReady(kind)) {error.value=missing(kind);return;} if(anyDirty.value) {error.value='请先保存所有修改，再调用真实 API。';return;} if(kind==='storyboard'&&!episode.value){error.value='请先选择集数。';return;} clearMessages(); busy.value=true; const requestKey=[project.value.id,project.value.version,kind,kind==='storyboard'?episode.value:''].join(':'); const request_id=requestIds[requestKey] ||= crypto.randomUUID(); try { const data=await api('/projects/'+encodeURIComponent(project.value.id)+'/jobs',{method:'POST',body:JSON.stringify({expected_version:project.value.version,kind,request_id,expected_provider_mode:domainFake.value===true?'fixture':'real',...(kind==='storyboard'?{episode_id:episode.value}:{})})}); delete requestIds[requestKey];if(!live(g))return; adopt(data.project); currentJob.value=data.job; notice.value='请求已提交。'; poll(data.job.id); } catch(e) {if(live(g))report(e);} finally {if(live(g))busy.value=false;} }
async function reassemblePlan(j:Obj, catalogChoices?:Record<string, number>) { if(!project.value || project.value.id!==j.project_id || busy.value || pendingJobs.value || anyDirty.value || !(catalogChoices ? j.catalog_candidate_review?.input_current : j.reassemblable)) return; const g=generation;clearMessages(); busy.value=true; try {const data=await api('/projects/'+encodeURIComponent(project.value.id)+'/reassemble-plan',{method:'POST',body:JSON.stringify({expected_version:project.value.version,source_job_id:j.id,...(catalogChoices?{catalog_candidate_assets:catalogChoices}:{})})});if(!live(g))return;adopt(data.project);currentJob.value=data.job;notice.value=catalogChoices?'已保存所选资产目录（0 API）。':'技术引用已重新装配（0 API）。原回执已保留。';await refreshBootstrap();}catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;} }
function resumePolling(p:Obj) { if(pollTimer) clearTimeout(pollTimer); const j=(p.jobs||[]).find((x:Obj)=>!x.kind?.startsWith('media_')&&['QUEUED','RUNNING'].includes(x.status)); currentJob.value=j||null; if(j) poll(j.id); }
async function poll(id:string, g=generation) { try { const data=await read('/jobs/'+encodeURIComponent(id)+'/progress',g); if(!live(g) || project.value?.id!==data.job.project_id)return; currentJob.value=data.job; if(['QUEUED','RUNNING'].includes(data.job.status)) pollTimer=setTimeout(()=>poll(id,g),4000); else if(anyDirty.value) { notice.value='任务已结束。请先保存或放弃当前修改，再刷新查看结果。'; } else {await syncWorkspace();} } catch(e) { if(live(g)&&e?.name!=='AbortError'){report(e);notice.value='任务状态暂时无法读取，正在自动重连。';pollTimer=setTimeout(()=>poll(id,g),5000);} } }
async function result(id:string) { if(jobDetails.value[id]) {delete jobDetails.value[id];return;} const g=generation;try {const detail=await read('/jobs/'+encodeURIComponent(id)+'/result',g);if(live(g))jobDetails.value[id]=detail;} catch(e) {if(live(g))report(e);} }

async function refreshCurrent() { if(!project.value) return; guarded(()=>void openProject(project.value!.id)); }
const parsedStoryboardEdit=computed(()=>{try{return JSON.parse(storyboardEdit.value?.content||'null');}catch{return null;}});
const storyboardHistory=computed(()=>jobList.value.filter((j:Obj)=>j.episode_id===episode.value && ['storyboard','storyboard_edit','storyboard_recovery'].includes(j.kind)));
async function beginStoryboardEdit(job?:Obj){
 if(!project.value||busy.value)return;
 if(anyDirty.value){error.value='请先保存或放弃当前修改，再打开分镜编辑。';return;}
 if(pendingJobs.value){error.value='请等待当前项目任务结束。';return;}
 const g=generation,p=project.value,eid=job?.episode_id||episode.value;
 if(job&&job.project_id!==p.id){error.value='请先切换到该任务所属项目。';return;}
 busy.value=true;clearMessages();
 try{
  const selected=p.workspace_detail!==undefined&&p.workspace_episode!==eid?await read(workspacePath(p.id,eid),g):p;
  const board=selected.storyboards?.[eid];
  let raw=board?.technical?JSON.stringify(board.technical,null,2):(board?.raw||''),sid=board?.source_job_id||board?.summary?.job_id;
  if(job){const detail=await read('/jobs/'+encodeURIComponent(job.id)+'/result',g);raw=detail.technical?JSON.stringify(detail.technical,null,2):(detail.raw||'');sid=detail.job.source_job_id||detail.job.id;}
  if(!live(g))return;
  if(!sid)throw Error('暂无原分镜任务可供编辑。');
  if(selected!==p)adopt(selected);episode.value=eid;storyboardEdit.value={projectId:p.id,episodeId:eid,sourceJobId:sid,baseVersion:selected.version,expectedSha:board?.result_sha256||p.empty_storyboard_sha256,content:raw,dirty:false,requestId:null};productionTab.value='production-storyboard';navigate('剧本流程');
 }catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;}
}
function changeStoryboard(text:string){if(!storyboardEdit.value||busy.value)return;storyboardEdit.value.content=text;storyboardEdit.value.dirty=true;storyboardEdit.value.requestId=null;}
function changeStoryboardShot(index:number,shotIndex:number,key:string,value:string){
 if(!['description','director_plan','video_direction','shot_scale'].includes(key))return;
 const obj=parsedStoryboardEdit.value;if(!obj?.segments?.[index])return;
 const row=obj.segments[index].segment||obj.segments[index];if(!row.shots?.[shotIndex])return;
 row.shots[shotIndex][key]=value;changeStoryboard(JSON.stringify(obj,null,2));
}
function closeStoryboardEdit(){if(busy.value)return;guarded(()=>{storyboardEdit.value=null;});}
async function saveStoryboardEdit(){
 const edit=storyboardEdit.value;if(!edit||!project.value||busy.value||!edit.dirty)return;
 if(pendingJobs.value){error.value='请等待当前项目任务结束。';return;}
 if(Object.values(dirty.value).some(Boolean)||assetPending.value||relationPending.value||formDirty.value||promptDirty.value){error.value='请先保存其他页面的修改。';return;}
 const g=generation;edit.requestId ||= crypto.randomUUID();busy.value=true;clearMessages();
 try{const data=await api('/projects/'+encodeURIComponent(edit.projectId)+'/storyboards/'+encodeURIComponent(edit.episodeId),{method:'PATCH',body:JSON.stringify({expected_version:edit.baseVersion,expected_result_sha256:edit.expectedSha,request_id:edit.requestId,source_job_id:edit.sourceJobId,content:edit.content})});if(!live(g))return;adopt(data.project);notice.value='分镜已保存为本地新版本，未调用 API。原始任务及回执保留。';await refreshBootstrap(g);}
 catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;}
}
async function recoverStoryboard(job:Obj){
 if(!project.value||busy.value)return;
 if(anyDirty.value||pendingJobs.value){error.value='请先保存修改并等待当前任务结束。';return;}
 if(job.project_id!==project.value.id){error.value='请先切换到任务所属项目。';return;}
 const g=generation,p=project.value,eid=job.episode_id,key=['recover',p.id,job.id,p.version].join(':');requestIds[key] ||= crypto.randomUUID();busy.value=true;clearMessages();
 try{const selected=p.workspace_detail!==undefined&&p.workspace_episode!==eid?await read(workspacePath(p.id,eid),g):p;const data=await api('/projects/'+encodeURIComponent(p.id)+'/storyboards/'+encodeURIComponent(eid),{method:'POST',body:JSON.stringify({expected_version:selected.version,expected_result_sha256:selected.storyboards?.[eid]?.result_sha256||selected.empty_storyboard_sha256,request_id:requestIds[key],source_job_id:job.id})});if(!live(g))return;delete requestIds[key];adopt(data.project);notice.value='已从原响应本地恢复分镜，API 请求为0次；原任务状态与计费未决标记保持原样。';await refreshBootstrap(g);}
 catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;}
}
async function createProject(startText=false) {
    if (busy.value || (startText && newSourceKind.value!=='production_draft')) return;
    let g=generation; clearMessages(); if(!newName.value.trim()) {error.value='请输入项目名称。';return;} if(inputMode.value==='paste'&&!newText.value.trim()) {error.value='请粘贴原始剧本。';return;} if(inputMode.value==='file'&&!newFile.value) {error.value='请选择 TXT、MD 或 DOCX 文件。';return;} busy.value=true; try { let body:Obj={name:newName.value.trim(),export_directory:newExportDirectory.value.trim(),dialogue_language:newDialogueLanguage.value,project_type:newDialogueLanguage.value==='zh'?'domestic':'overseas',source_kind:newSourceKind.value}; if(startText) body.start_text_analysis=true; if(inputMode.value==='paste') body.source_text=newText.value; else {const file=newFile.value!; if(!/\.(txt|md|docx)$/i.test(file.name)) throw Error('请选择 TXT、MD 或 DOCX 文件。'); const bytes=new Uint8Array(await file.arrayBuffer()); let binary=''; for(let i=0;i<bytes.length;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192)); body.filename=file.name; body.file_base64=btoa(binary); }  const p=await api('/projects',{method:'POST',body:JSON.stringify(body)}); if(!live(g))return; resetReads();g=generation; dialog.value=''; newName.value='';newText.value='';newDialogueLanguage.value='zh';newSourceKind.value='raw';newFile.value=null; episode.value='';adopt(p);await refreshBootstrap(g);if(live(g))notice.value=startText?'制作稿已导入，后台将自动完成全剧文本分析。':'项目已创建。'; } catch(e) {if(live(g))report(e);} finally {if(live(g))busy.value=false;} }
function fileSelected(e:Event) {newFile.value=(e.target as HTMLInputElement).files?.[0]||null;}
function ensureEpisode() { relations.value.episodes ||= {}; relations.value.episodes[episode.value] ||= {scenes:[],unresolved:[]}; return relations.value.episodes[episode.value]; }
function addScene() { ensureEpisode().scenes.push({scene_id:'',place:'',time_layer:'PRESENT',return_to:'',source_paragraph_ids:[],source_evidence_ids:[],location_refs:[],people:[]}); mark('relations'); }
function addPerson(s:Obj) { s.people ||= []; s.people.push({person_ref:'',look_refs:[],location_refs:[],presence_rule:''});mark('relations'); }
function arrayText(a:any) {return Array.isArray(a)?a.join(', '):'';}
function setArray(o:Obj,key:string,event:Event) {o[key]=(event.target as HTMLInputElement).value.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean);mark('relations');}
function setMulti(o:Obj,key:string,event:Event) { o[key]=Array.from((event.target as HTMLSelectElement).selectedOptions).map(x=>x.value); mark('relations'); }
function applyRelationJson() { try {const v=JSON.parse(relationJson.value);if(!v||!Array.isArray(v.scenes)||!Array.isArray(v.unresolved)) throw Error('须包含 scenes 和 unresolved 数组。');relations.value.episodes[episode.value]=v;mark('relations');relationPending.value=false;relationError.value='';} catch(e:any) {relationError.value=e.message;} }
const assets = computed(()=> {try {const a=JSON.parse(assetsText.value);return Array.isArray(a)?a:[];} catch{return [];} });
const characterNames = computed(()=>new Map<string,string>(assets.value.filter((a:Obj)=>a&&assetType(a)==='CHARACTER').map((a:Obj)=>[a.asset_id||a.id,a.name])));
function assetName(a:Obj) {
 const type=assetType(a);
 const owner=type==='CHARACTER'?a.asset_id||a.id:type==='LOOK'?a.parent_asset_id:null;
 const raw=owner?characterNames.value.get(owner):undefined;
 const label=owner&&!groupReference(a)&&!dirty.value.assets?project.value?.character_labels?.[owner]?.name:undefined;
 return assetCaption(a,raw,label);
}
function assetType(a:Obj) {return a.type || a.asset_type || a.category || a.kind || '其他';}
function editAssetItem(i:number) {editAsset.value=i; assetEditor.value=JSON.stringify(assets.value[i],null,2);assetError.value='';}
const assetEditor=ref('');
const assetOptions = computed(()=>assets.value.map((a:Obj)=>({id:String(a.id || a.asset_id || ''),name:assetName(a),type:String(assetType(a)),parent:String(a.parent_asset_id || '')})).filter((a:Obj)=>a.id));
function applyAsset() {try { const item=JSON.parse(assetEditor.value); if(!item||Array.isArray(item)||typeof item!=='object') throw Error('资产须为 JSON 对象。');const a=JSON.parse(assetsText.value);a[editAsset.value]=item;assetsText.value=JSON.stringify(a,null,2);mark('assets');editAsset.value=-1;assetPending.value=false;assetError.value='';}catch(e:any){assetError.value=e.message;}}

const orderedAssets=computed(()=>orderCharacterOutfits<Obj>(assets.value));
const filteredAssets=computed(()=>orderedAssets.value.filter((a:Obj)=>libraryVisible(a) && (assetFilter.value==='ALL'||assetType(a)===assetFilter.value) && (assetName(a)+' '+(a.asset_id||a.id||'')+' '+(a.description||'')).toLowerCase().includes(assetSearch.value.toLowerCase())));
const usageEditable=computed(()=>definitionForm.value.usage_rules == null || (typeof definitionForm.value.usage_rules==='object' && !Array.isArray(definitionForm.value.usage_rules)));
const selectedAsset=computed(()=>assets.value.find((a:Obj)=>(a.asset_id||a.id)===selectedAssetId.value));
const bindings=computed(()=>{const id=selectedAssetId.value, result:Obj[]=[];for(const [ep,rel] of Object.entries(relations.value.episodes||{}) as [string,Obj][]) for(const scene of rel.scenes||[]) {let roles:string[]=[];if((scene.location_refs||[]).includes(id)) roles.push('场景地点');for(const person of scene.people||[]) {if(person.person_ref===id) roles.push('人物');if((person.look_refs||[]).includes(id)) roles.push('人物造型');if((person.location_refs||[]).includes(id)) roles.push('人物位置');}if(roles.length) result.push({ep,scene:scene.scene_id,place:scene.place,roles:roles.join('、')});}return result;});
function selectAsset(id:string){ if(id===selectedAssetId.value)return;const open=()=>{selectedAssetId.value=id;formError.value='';formDirty.value=false;promptDirty.value=false;promptText.value=project.value?.asset_prompts?.[id]?.text||'';const a=assets.value.find((x:Obj)=>(x.asset_id||x.id)===id);assetForm.value=a?plainClone(a):null;try {definitionWasString.value=typeof a?.definition==='string';const d=definitionWasString.value?JSON.parse(a.definition):a?.definition||{};if(!d||typeof d!=='object'||Array.isArray(d))throw Error('定义不是对象');definitionForm.value=plainClone(d);}catch(e:any){definitionForm.value={};formError.value='资产定义无法读取，请在高级 JSON 中修复：'+e.message;}}; if(formDirty.value || promptDirty.value) {pending.value=open;dialog.value='discard';} else open(); }
function fieldText(o:Obj,key:string){return typeof o?.[key]==='string'?o[key]:'';}
function definitionField(key:string,e:Event){definitionForm.value[key]=(e.target as HTMLInputElement).value;formDirty.value=true;}
function usageField(key:string,e:Event){definitionForm.value.usage_rules ||= {};definitionForm.value.usage_rules[key]=(e.target as HTMLInputElement).value.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean);formDirty.value=true;}
function usageString(key:string,e:Event){definitionForm.value.usage_rules ||= {};definitionForm.value.usage_rules[key]=(e.target as HTMLInputElement).value;formDirty.value=true;}
function usageEpisodes(e:Event){definitionForm.value.usage_rules ||= {};definitionForm.value.usage_rules.episode_ids=Array.from((e.target as HTMLSelectElement).selectedOptions).map(x=>x.value);formDirty.value=true;}
function applyForm(){if(!assetForm.value||formError.value)return;try {const next=plainClone(assetForm.value);next.definition=definitionWasString.value?JSON.stringify(definitionForm.value):plainClone(definitionForm.value);const list=JSON.parse(assetsText.value), i=list.findIndex((x:Obj)=>(x.asset_id||x.id)===selectedAssetId.value);if(i<0)throw Error('找不到当前资产');list[i]=next;assetsText.value=JSON.stringify(list,null,2);formDirty.value=false;mark('assets');notice.value='修改已应用到资产清单，请保存资产以写入项目。';}catch(e:any){formError.value=e.message;}}
function toRelations(ep?:string){if(ep && ep!==episode.value && anyDirty.value){error.value='请先保存当前修改，再切换集数编辑关系。';return;}if(ep)episode.value=ep;productionTab.value='production-planning';navigate('剧本流程');setTimeout(()=>document.getElementById('relation-editor')?.scrollIntoView({behavior:'smooth',block:'start'}),50);}

const selectedPrompt=computed(()=>project.value?.asset_prompts?.[selectedAssetId.value] || {});
async function savePrompt(){if(!project.value||!selectedAssetId.value)return;const g=generation;if(formDirty.value||dirty.value.assets){error.value='请先应用并保存资产修改，再保存提示词。';return;}clearMessages();busy.value=true;try {const p=await api('/projects/'+encodeURIComponent(project.value.id),{method:'PATCH',body:JSON.stringify({expected_version:project.value.version,asset_prompts:{[selectedAssetId.value]:{text:promptText.value,expected_input_sha256:selectedPrompt.value.current_input_sha256}}})});if(!live(g))return;project.value=p;promptDirty.value=false;notice.value='图片提示词已保存。';await refreshBootstrap();}catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;}}
async function launchPrompts(){if(!project.value||busy.value||pendingJobs.value)return;if(domainFake.value===null){error.value='执行模式尚未确认，请稍后重试。';return;}const g=generation;if(anyDirty.value){error.value='请先保存所有修改。';return;}const visibleIds=new Set(assets.value.filter(libraryVisible).map((a:Obj)=>a.asset_id||a.id));const ids=batchAssets.value.filter(id=>visibleIds.has(id)&&project.value?.asset_prompts?.[id]?.available);if(!ids.length){error.value='请选择可绘制的资产。';return;}if(!project.value.draft?.confirmed){error.value='请先确认制作稿。';return;}clearMessages();busy.value=true;const key=[project.value.id,project.value.version,'asset_prompts',...ids.slice().sort()].join(':');const request_id=requestIds[key] ||= crypto.randomUUID();try{const data=await api('/projects/'+encodeURIComponent(project.value.id)+'/jobs',{method:'POST',body:JSON.stringify({expected_version:project.value.version,kind:'asset_prompts',asset_ids:ids,request_id,expected_provider_mode:domainFake.value===true?'fixture':'real'})});delete requestIds[key];if(!live(g))return;adopt(data.project);currentJob.value=data.job;notice.value='提示词生成请求已提交；不会自动生成图片。';poll(data.job.id);}catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;}}

function toggleBatch(id:string,e:Event){const checked=(e.target as HTMLInputElement).checked;batchAssets.value=checked?[...new Set([...batchAssets.value,id])]:batchAssets.value.filter(x=>x!==id);}

function applyLibraryJson(){const id=selectedAssetId.value;applyAsset();if(!assetError.value){selectedAssetId.value='';selectAsset(id);}}
function isUnintegratedMedia(step:Obj) {return step.status==='not_integrated' || ['image_integration','video_integration','image_generation','image_approval','library_publish'].includes(step.id);}
async function integration(step:Obj) {if(!project.value)return;const g=generation;if(anyDirty.value){error.value='请先保存所有修改。';return;}busy.value=true;try {const p=await api('/projects/'+encodeURIComponent(project.value.id)+'/integration',{method:'POST',body:JSON.stringify({expected_version:project.value.version,step_id:step.id,status:step.status==='done'?'pending':'done'})});if(!live(g))return;adopt(p);notice.value='接入进度已更新。';}catch(e){if(live(g))report(e);}finally{if(live(g))busy.value=false;}}
async function loadInitial(){
 initializing.value=true;startupFailed.value=false;const g=generation;
 try {
  await refreshBootstrap(g);if(!live(g))return;
  let saved='';try{saved=localStorage.getItem('r52-selected-project')||'';}catch{}
  if(page.value==='项目 Agent')saved=new URL(location.href).searchParams.get('project_id')||saved;
  const available=boot.value.projects||[];
  const entry=new URL(location.href);
  const linked=['剧本流程','自动剪辑'].includes(page.value) && entry.searchParams.get('project_id');
  if(linked){
   if(!available.some((row:Obj)=>row.id===linked))throw Error('链接中的项目已移除或不在本工作台。请从项目管理查看现有项目。');
   saved=linked;
   if(entry.searchParams.get('view')==='storyboard')productionTab.value='production-storyboard';
  }
  const id=(available.some((p:Obj)=>p.id===saved)&&saved) || (available.some((p:Obj)=>p.id===boot.value.active_project_id)&&boot.value.active_project_id) || available[0]?.id;
  if(id && !(await openProject(id)))startupFailed.value=!project.value;
  if(linked && project.value?.id===linked && location.href===entry.href){
   // The URL opens exactly one project; later navigation follows the user's selection.
   entry.searchParams.delete('project_id');
   entry.searchParams.delete('view');
   history.replaceState(history.state,'',entry);
  }
 }catch(e){if(live(g)){report(e);startupFailed.value=true;}}
 finally{initializing.value=false;}
}
onMounted(()=>{ readRoute();window.addEventListener('hashchange',readRoute);void loadInitial(); });
onUnmounted(()=>{window.removeEventListener('hashchange',readRoute);resetReads();});
return {agent,productionTab,stylePending,storyboardEdit,parsedStoryboardEdit,storyboardHistory,beginStoryboardEdit,changeStoryboard,changeStoryboardShot,closeStoryboardEdit,saveStoryboardEdit,recoverStoryboard,boot,project,initializing,startupFailed,loadInitial,workspaceLoading,workspaceError,workspaceReady,loadProduction,syncWorkspace,page,episode,source,draft,assetsText,relations,relationJson,dirty,anyDirty,busy,notice,error,conflict,dialog,newName,newText,newExportDirectory,newDialogueLanguage,newSourceKind,inputMode,newFile,pending,jobDetails,currentJob,editAsset,assetError,relationError,assetPending,relationPending,assetSearch,assetFilter,selectedAssetId,batchAssets,assetForm,definitionForm,formDirty,formError,definitionWasString,promptDirty,promptText,showAdvanced,showSource,showDraft,navGroups,readRoute,navigate,jobFilter,filteredJobs,episodes,activeRelation,activeStoryboard,jobList,pendingJobs,profile,domainFake,isOffline,needsRelationBinding,stepReady,missing,episodeLabel,label,report,clearMessages,loadEditors,syncRelationJson,adopt,refreshBootstrap,openProject,guarded,proceedDiscard,chooseProject,enterProject,chooseEpisode,mark,save,doAction,launch,reassemblePlan,resumePolling,poll,result,refreshCurrent,createProject,fileSelected,ensureEpisode,addScene,addPerson,arrayText,setArray,setMulti,applyRelationJson,assets,assetName,assetType,editAssetItem,assetEditor,assetOptions,applyAsset,filteredAssets,usageEditable,selectedAsset,bindings,selectAsset,fieldText,definitionField,usageField,usageString,usageEpisodes,applyForm,toRelations,selectedPrompt,savePrompt,launchPrompts,toggleBatch,applyLibraryJson,isUnintegratedMedia,integration};
}
export type FlowSession = ReturnType<typeof useFlowSession>;
