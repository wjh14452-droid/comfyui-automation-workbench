<script setup lang="ts">
import {computed,onActivated,onDeactivated,onBeforeUnmount,ref,watch} from 'vue';
import MoreRows from './MoreRows.vue';
import FolderImport from './FolderImport.vue';
import AssetSceneUsage from './AssetSceneUsage.vue';
import {useFlow} from '../context';
import {imageLibraryVisible,imageEligible,missingImageRows,imageRouteEnabled,groupReference,orderCharacterOutfits} from '../library-policy';
import {cardImage,uploadImageCandidate,generateImages,getMediaLibrary,getMediaSettings,mediaError,mediaStatus,pollOriginalMediaJob,reviewCandidate,approveLatestAssets,assetManifestDownload,type MediaAsset,type MediaCandidate,type MediaLibrary,type MediaMode,type MediaObject} from '../media-api';
const flow=useFlow();
const emit=defineEmits<{(e:'edit-asset'):void}>();
const {project,anyDirty,busy,adopt,assetName,assetType,label}=flow;
const library=ref<MediaLibrary|null>(null),mode=ref<MediaMode|null>(null),loading=ref(false),submitting=ref(false),error=ref(''),notice=ref('');
const imageProtocol=ref(''),imageConfigured=ref(false);
const filter=ref('ALL'),search=ref(''),selectedIds=ref<string[]>([]),candidateCount=ref(1),focusId=ref(''),previewId=ref(''),large=ref(false),reviewNote=ref(''),viewMode=ref<'grid'|'list'>('grid'),zoom=ref(1);
let generation=0,timer:ReturnType<typeof setTimeout>|undefined,controller:AbortController|undefined;
let active=true,inflight:Promise<void>|undefined;
const requestIds=new Map<string,string>();
const rows=computed(()=>(library.value?.assets||[]).filter(imageLibraryVisible));
const displayRows=computed(()=>orderCharacterOutfits(rows.value));
const visible=computed(()=>displayRows.value.filter(a=>(filter.value==='ALL'||(filter.value==='GROUP'?groupReference(a):filter.value==='LOOK'?assetType(a)==='LOOK'&&!groupReference(a):assetType(a)===filter.value))&&(!search.value||[assetName(a),a.asset_id,a.description,a.character_label?.basis,a.expected_identity].join(' ').toLowerCase().includes(search.value.toLowerCase()))));
// This window controls painting only. Selection, filtering and generation use the full list.
const shown=ref(60),manifestOpen=ref(false),jobsOpen=ref(false);
const manifestCount=ref(80),jobCount=ref(60);
const selectedSet=computed(()=>new Set(selectedIds.value));
const rendered=computed(()=>visible.value.slice(0,shown.value));
const galleryScroller=ref<HTMLElement>();
watch([filter,search,()=>project.value?.id],()=>{
 shown.value=60;
 if(galleryScroller.value)galleryScroller.value.scrollTop=0;
});
const focus=computed(()=>rows.value.find(a=>a.asset_id===focusId.value));
const candidates=computed(()=>focus.value?.candidates||[]);
const candidate=computed(()=>candidates.value.find(c=>c.id===previewId.value));
const activeJobs=computed(()=>(library.value?.jobs||[]).some(j=>['QUEUED','RUNNING'].includes(j.status)));
const importing=ref(false);
const locked=computed(()=>submitting.value||importing.value||busy.value||anyDirty.value||!mode.value);
const missingImages=computed(()=>missingImageRows(rows.value));
const batchImages=computed(()=>rows.value.filter(a=>!a.candidates.length&&a.available!==false&&a.prompt_status==='current'&&(!a.missing?.length||a.missing.every((m:any)=>m.code==='OUTFIT_BASE_REVIEW_REQUIRED'))));
const waitingReference=computed(()=>rows.value.filter(a=>!a.candidates.length&&a.missing?.some((m:any)=>m.code==='OUTFIT_BASE_REVIEW_REQUIRED')).length);
const deferredError=computed(()=>(library.value?.deferred_images||[]).find((item:any)=>item.error)?.error||'');
const imageJobs=computed(()=>library.value?.jobs||[]);
function sourceLabel(c:MediaCandidate){if(c.source==='manual_upload')return '本机上传';if(c.provider_mode==='fixture')return '离线模拟';if(c.source==='comfyui'||c.source==='local')return '本地生成';if(c.source==='openai-images'||c.source==='external')return '外部生成';return '图片生成';}
// Only a review response may change the selected video reference.
const importedPreviews=ref(new Map<string,string>());
function pendingUpload(a:MediaAsset){
 const id=importedPreviews.value.get(a.asset_id);
 return id?a.candidates.find(c=>c.id===id&&c.status==='PENDING_REVIEW'&&!c.stale):undefined;
}
function cover(a:MediaAsset){return pendingUpload(a)||a.candidates.find(c=>c.id===a.selected_candidate_id)||a.candidates[a.candidates.length-1];}
function showUploads(pid:string,revision:number,items:MediaCandidate[]){
 const view=library.value;
 if(!active||project.value?.id!==pid||!view||!Number.isInteger(revision)||revision<view.version)return;
 view.version=revision;
 for(const item of items){
  if(!item?.id||!item.url||!item.asset_id)continue;
  const asset=view.assets.find(a=>a.asset_id===item.asset_id);
  if(!asset)continue;
  const existing=asset.candidates.find(c=>c.id===item.id);
  if(!existing)asset.candidates.push(item);
  if((existing||item).status!=='PENDING_REVIEW')continue;
  importedPreviews.value.set(item.asset_id,item.id);
  if(asset.image_status!=='APPROVED')asset.image_status='PENDING_REVIEW';
  if(focusId.value===item.asset_id)changePreview(item.id);
 }
}
function manifestStatus(a:MediaAsset){const selected=a.candidates.find(c=>c.id===a.selected_candidate_id);if(selected?.stale)return '已失效';if(selected?.status==='APPROVED')return '已批准';return a.candidates.length?'待审核':'待上传或生成';}
function eligible(a:MediaAsset){return imageEligible(a);}
function pick(a:MediaAsset){focusId.value=a.asset_id;previewId.value=cover(a)?.id||'';reviewNote.value='';zoom.value=1;}
function changePreview(id:string){previewId.value=id;reviewNote.value='';zoom.value=1;}
function move(offset:number){const i=candidates.value.findIndex(c=>c.id===previewId.value);const next=candidates.value[i+offset];if(next)changePreview(next.id);}
function editFocused(){const id=focus.value?.asset_id;if(!id)return;flow.guarded(()=>{flow.selectAsset(id);emit('edit-asset');});}
function toggle(id:string){selectedIds.value=selectedIds.value.includes(id)?selectedIds.value.filter(x=>x!==id):[...selectedIds.value,id];}
function selectVisible(){
 const eligibleIds=new Set(visible.value.filter(eligible).map(a=>a.asset_id));
 selectedIds.value=Array.from(new Set([...selectedIds.value,...rows.value.filter(a=>eligibleIds.has(a.asset_id)).map(a=>a.asset_id)]));
}
function live(g:number,pid:string){return active&&generation===g&&project.value?.id===pid;}
function stop(){generation++;if(timer)clearTimeout(timer);timer=undefined;controller?.abort();controller=undefined;inflight=undefined;loading.value=false;}
function load():Promise<void>{
 if(!active)return Promise.resolve();
 if(inflight)return inflight;
 const pending=readLibrary();inflight=pending;
 void pending.finally(()=>{if(inflight===pending)inflight=undefined;});
 return pending;
}
async function refreshAfterMutation(){const previous=inflight;if(previous)await previous;return load();}
async function readLibrary(){
 const pid=project.value?.id;if(!pid)return;const g=generation;if(timer)clearTimeout(timer);timer=undefined;const c=new AbortController();controller=c;loading.value=true;
 try{const [data,settings]=await Promise.all([getMediaLibrary(pid,c.signal,project.value?.version),getMediaSettings(c.signal)]);if(!live(g,pid)||data.version<(library.value?.version??0))return;library.value=data;mode.value=settings.effective_mode||settings.mode;imageProtocol.value=settings.image?.protocol||settings.image?.kind||'';imageConfigured.value=settings.image?.configured===true;
  if(!anyDirty.value)void flow.syncWorkspace(data.version);
  const availableIds=new Set(data.assets.map(a=>a.asset_id));selectedIds.value=selectedIds.value.filter(id=>availableIds.has(id));
  if(!focus.value&&displayRows.value[0])pick(displayRows.value[0]);else if(!candidate.value&&focus.value)previewId.value=cover(focus.value)?.id||'';
  error.value='';if(activeJobs.value){if(timer)clearTimeout(timer);timer=setTimeout(()=>void load(),2000);}
 }catch(e:any){if(live(g,pid)&&e.name!=='AbortError')error.value=e.message;}finally{if(live(g,pid))loading.value=false;}
}
function version(){return library.value?.version??project.value?.version;}
async function mutate(kind:string,payload:Record<string,any>,action:(pid:string,body:any)=>Promise<any>){
 if(locked.value||!project.value)return;const pid=project.value.id,g=generation;const expected_version=version();const key=JSON.stringify([pid,expected_version,kind,payload]);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}submitting.value=true;error.value='';notice.value='';
 try{
  const data=await action(pid,{expected_version,request_id,...payload});
  requestIds.delete(key);
  if(!live(g,pid))return;
  if(data.project&&!anyDirty.value)adopt(data.project,false);
  else if((kind.startsWith('review:')||kind.startsWith('upload:'))&&Number.isInteger(data.version)&&project.value&&data.version>project.value.version)project.value.version=data.version;
  if(kind.startsWith('upload:')&&data.candidate?.url&&data.candidate.status==='PENDING_REVIEW'){
   showUploads(pid,data.version,[data.candidate]);
   void refreshAfterMutation();
   return;
  }
  notice.value=kind.startsWith('poll:')?'已提交原供应商任务查询。':kind==='images'?'已提交批量生成。'+(data.deferred?.length?`${data.deferred.length} 项将在首套服装批准后继续。`:''):'操作已完成。';
  await refreshAfterMutation();
 }catch(e:any){
  if(live(g,pid)){
   if(e.code==='VERSION_CONFLICT')await refreshAfterMutation();
   if(live(g,pid)){error.value=e.message;if(e.details)error.value+=' '+mediaError(e.details);}
  }
 }finally{if(live(g,pid))submitting.value=false;}
}
function generate(){const valid=new Set(rows.value.filter(eligible).map(a=>a.asset_id));const ids=selectedIds.value.filter(id=>valid.has(id));if(!ids.length||!mode.value)return;void mutate('images',{asset_ids:ids,candidate_count:Number(candidateCount.value),expected_provider_mode:mode.value,compact_result:true},generateImages);}
function generateMissing(route:'comfyui'|'openai-images'){if(!mode.value||!batchImages.value.length||activeJobs.value||locked.value)return;if(!imageRouteEnabled(mode.value,imageProtocol.value,imageConfigured.value,route))return;const ids=batchImages.value.map(a=>a.asset_id);void mutate('images',{asset_ids:ids,candidate_count:1,expected_provider_mode:mode.value,defer_outfit_bases:true,compact_result:true},generateImages);}
async function uploadCandidate(e:Event){const input=e.target as HTMLInputElement,file=input.files?.[0],a=focus.value;input.value='';if(!file||!a||locked.value||!project.value||!mode.value)return;const pid=project.value.id,g=generation,uploadMode=mode.value;try{const data=await new Promise<string>((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(String(r.result).split(',')[1]||'');r.onerror=()=>reject(Error('图片读取失败'));r.readAsDataURL(file)});if(!live(g,pid)||mode.value!==uploadMode)return;let uploaded='';await mutate('upload:'+a.asset_id,{filename:file.name,data_base64:data,expected_provider_mode:uploadMode,compact_result:true},async(pid,body)=>{const result=await uploadImageCandidate(pid,a.asset_id,body);uploaded=result.candidate.id;return result});if(uploaded&&live(g,pid)&&mode.value===uploadMode&&focusId.value===a.asset_id){previewId.value=uploaded;notice.value='新图待审核，批准并选定后才会用于视频。';}}catch(e:any){if(live(g,pid)&&mode.value===uploadMode)error.value=e.message||'图片读取失败';}}
function review(action:'approve'|'reject'|'select'){const a=focus.value,c=candidate.value;if(!a||!c)return;void mutate('review:'+a.asset_id+':'+c.id,{action,compact_result:true,...(reviewNote.value.trim()?{note:reviewNote.value.trim()}:{})},(pid,body)=>reviewCandidate(pid,a.asset_id,c.id,body));}
async function approveAll(){
 if(locked.value||!project.value)return;const pid=project.value.id,g=generation;const expected_version=version();const key=JSON.stringify([pid,expected_version,'approve_latest']);let request_id=requestIds.get(key);if(!request_id){request_id=crypto.randomUUID();requestIds.set(key,request_id);}submitting.value=true;error.value='';notice.value='';
 try{const data=await approveLatestAssets(pid,{expected_version,request_id,compact_result:true});requestIds.delete(key);if(!live(g,pid))return;if(data.project&&!anyDirty.value)adopt(data.project,false);const skipped=data.summary.skipped;notice.value=`已批准 ${data.summary.approved.length} 项。`+(skipped.length?`另有 ${skipped.length} 项尚未批准。`:'');await refreshAfterMutation();}catch(e:any){if(live(g,pid))error.value=e.message;}finally{if(live(g,pid))submitting.value=false;}
}
function queryOriginal(j:MediaObject){if(j.status!=='UNKNOWN'||!j.provider_request_id||!mode.value)return;void mutate('poll:'+j.id,{expected_provider_mode:mode.value},(pid,body)=>pollOriginalMediaJob(pid,j.id,body));}
function folderFinished(pid:string){
 if(project.value?.id!==pid)return;
 importing.value=false;
 if(!active)return;
 if(library.value?.version>project.value.version)project.value.version=library.value!.version;
 void refreshAfterMutation();
}
watch(()=>project.value?.id,()=>{stop();importing.value=false;importedPreviews.value.clear();library.value=null;mode.value=null;focusId.value='';previewId.value='';selectedIds.value=[];large.value=false;error.value='';notice.value='';submitting.value=false;void load();},{immediate:true});
onActivated(()=>{active=true;submitting.value=false;void load();});
onDeactivated(()=>{active=false;stop();});
onBeforeUnmount(()=>{active=false;stop();});
</script>
<template>
 <section class="panel media-library">
 <div class="panel-head"><div><h3>资产图片</h3></div><div class="actions"><button class="primary" :disabled="locked||activeJobs||!rows.length" @click="approveAll">批准全部资产</button><button class="ghost" :disabled="loading||submitting" @click="load">{{ loading?'读取中…':'刷新图片与状态' }}</button></div></div>
 <details v-if="project" class="asset-manifest" @toggle="manifestOpen=($event.target as HTMLDetailsElement).open"><summary>资产清单（{{ rows.length }}）</summary><div class="actions left"><a :href="assetManifestDownload(project.id)" download>下载 CSV 和 JSON</a></div><div class="table-wrap"><table><thead><tr><th>编号</th><th>名称</th><th>类型</th><th>图片状态</th></tr></thead><tbody><tr v-for="a in manifestOpen?displayRows.slice(0,manifestCount):[]" :key="a.asset_id"><td>{{a.asset_id}}</td><td><button class="link" @click="pick(a)">{{assetName(a)}}</button></td><td>{{label(assetType(a))}}</td><td>{{manifestStatus(a)}}</td></tr><tr v-if="manifestOpen&&manifestCount<displayRows.length"><td colspan="4"><MoreRows :key="manifestCount" @more="manifestCount+=80" /></td></tr></tbody></table></div></details>
 <FolderImport v-if="project && mode" :project-id="project.id" :version="version()" :mode="mode" :assets="rows" :disabled="locked||activeJobs" @started="importing=true" @received="showUploads" @finished="folderFinished" />
 
 
 <p v-if="anyDirty" class="inline-error">请先保存修改再生成或审核图片。</p>
 <p v-if="error" class="inline-error" role="alert">{{ error }}</p><p v-if="notice" class="media-notice" role="status">{{ notice }}</p>
 <p v-if="deferredError" class="inline-error" role="alert">{{ deferredError }}</p>
 <div class="gallery-header"><div class="filter-row"><button v-for="f in ['ALL','CHARACTER','LOOK','LOCATION','PROP','GROUP','VOICE']" :key="f" :class="{selected:filter===f}" @click="filter=f">{{ f==='ALL'?'全部':label(f) }}</button></div><div class="gallery-search"><input v-model="search" placeholder="搜索资产编号或名称" aria-label="搜索图片资产"><button :class="{selected:viewMode==='grid'}" @click="viewMode='grid'">网格</button><button :class="{selected:viewMode==='list'}" @click="viewMode='list'">列表</button></div></div>
 <div class="media-toolbar"><button v-if="imageProtocol==='comfyui' && mode==='real'" title="仅生成无候选图片的资产" class="primary" :disabled="locked||activeJobs||!imageConfigured||!batchImages.length" @click="generateMissing('comfyui')">本地补图（{{ batchImages.length }}）</button><button v-else-if="imageProtocol==='openai-images' && mode==='real'" class="primary" :disabled="locked||activeJobs||!imageConfigured||!batchImages.length" @click="generateMissing('openai-images')">外部补图（{{ batchImages.length }}）</button><span class="subtle" v-if="waitingReference">{{ waitingReference }} 项待首套服装批准</span><button v-if="mode==='real' && (!imageConfigured || !imageProtocol)" class="link" @click="flow.navigate('设置')">设置图片接口</button></div><div class="media-toolbar"><button class="ghost" @click="selectVisible">勾选当前可生成项</button><button v-if="selectedIds.length" class="ghost" @click="selectedIds=[]">清空勾选</button><label>每项候选数<select v-model="candidateCount" :disabled="submitting"><option :value="1">1 张</option><option :value="2">2 张</option><option :value="3">3 张</option><option :value="4">4 张</option></select></label><button class="primary" :disabled="locked||!selectedIds.length||activeJobs" @click="generate">{{ submitting?'提交中…':'生成所选图片' }}（{{ selectedIds.length }} 项）</button></div>
 <div class="gallery-layout"><div ref="galleryScroller"><div class="image-asset-grid" :class="{list:viewMode==='list'}"><article v-for="a in rendered" :key="a.asset_id" class="image-asset" :class="{focused:focusId===a.asset_id}"><button class="image-cover" @click="pick(a)" :title="a.missing?.length ? a.missing.map((m:any)=>m.message).join('；') : !eligible(a) ? (a.available===false?'此资产不可绘制':'请先保存当前图片提示词') : ''"><img v-if="cover(a)?.url" :src="cardImage(cover(a)!)" :alt="assetName(a)+'候选缩略图'" loading="lazy"><span v-else>{{ a.available===false?'不可绘制':'暂无候选' }}</span></button><div class="image-asset-info"><label><input type="checkbox" :checked="selectedSet.has(a.asset_id)" :disabled="!eligible(a)||submitting" :title="!eligible(a)?(a.available===false?'此资产不可绘制':'请先保存提示词或补齐缺项'):''" :aria-label="'选择 '+assetName(a)" @change="toggle(a.asset_id)"><button class="asset-name" @click="pick(a)"><strong>{{ assetName(a) }}</strong><small v-if="a.expected_identity" class="asset-code">{{ a.character_label?.basis||'角色设定' }} · {{ a.expected_identity }}</small><small class="asset-code">{{ a.asset_id }}</small><small v-if="pendingUpload(a)" class="chip">新图待审核</small></button></label></div></article></div><MoreRows v-if="shown<visible.length" :key="shown" @more="shown+=60" /><p v-if="loading && !library" class="subtle" role="status">正在读取资产库…</p><p v-else-if="library && !visible.length" class="subtle">暂无匹配资产。</p></div>
 <section v-if="focus" class="candidate-review"><div class="panel-head"><div><h3>{{ assetName(focus) }} · 候选审核</h3><small v-if="focus.expected_identity" class="subtle">{{ focus.character_label?.basis||'角色设定' }} · {{ focus.expected_identity }}　{{ focus.asset_id }}</small></div><div><span class="chip">{{ candidates.length }} 张候选</span> <button class="ghost" @click="editFocused">编辑定义和提示词</button></div></div>
 <AssetSceneUsage v-if="project" :key="project.id+':'+focus.asset_id" :pid="project.id" :aid="focus.asset_id" :version="project.version"/>
 <p v-if="focus.missing?.length" class="inline-error">{{ focus.missing.map((m:any)=>m.message).join('；') }}</p><p v-else-if="!eligible(focus)" class="inline-error">{{ focus.available===false?'此资产不可绘制':'请先保存当前图片提示词' }}</p><label>从本机选择新图<input type="file" accept="image/png,image/jpeg,image/webp" :disabled="locked||focus.available===false" @change="uploadCandidate"></label><template v-if="candidate"><div class="review-layout"><button class="review-preview" @click="large=true"><img :src="candidate.url" :alt="assetName(focus)+'当前候选大图'"><small>点击查看大图</small></button><div class="review-controls"><strong>{{ mediaStatus(candidate.status) }}</strong><span v-if="focus.selected_candidate_id===candidate.id" class="chip good">当前选定参考图</span><span v-if="candidate.stale" class="chip warn">输入已变化 · 历史候选</span><p>交付尺寸：{{ candidate.width || '未知' }} × {{ candidate.height || '未知' }}</p><p v-if="candidate.original_width">原始文件：{{ candidate.original_width }} × {{ candidate.original_height }}<span v-if="candidate.processing?.upscaled"> · 已等比放大交付，不代表原生2K细节</span><span v-else-if="candidate.processing"> · 等比缩放/白边，未裁切主体</span></p><p v-if="candidate.original_url"><a :href="candidate.original_url" target="_blank" rel="noopener">查看原始图片文件</a></p><p :title="`候选编号：${candidate.id}${candidate.job_id ? '；任务编号：'+candidate.job_id : ''}`">来源：{{ sourceLabel(candidate) }} · 候选{{ candidates.findIndex(c=>c.id===candidate!.id)+1 }}</p><label>审核备注（可选）<textarea v-model="reviewNote" rows="2" :disabled="submitting" placeholder="记录本张候选的审核意见"></textarea></label><div class="actions left"><button :disabled="locked||candidate.status==='APPROVED'||candidate.stale" @click="review('approve')">{{ candidate.status==='REJECTED'?'重新批准并选定此候选':'批准并选定此候选' }}</button><button :disabled="locked||candidate.status==='REJECTED'" @click="review('reject')">拒绝此候选</button><button class="primary" :disabled="locked||candidate.status!=='APPROVED'||candidate.stale||focus.selected_candidate_id===candidate.id" @click="review('select')">{{ focus.selected_candidate_id?'替换图片选择':'选定为参考图' }}</button></div><div class="actions left"><button :disabled="candidates[0]?.id===candidate.id" @click="move(-1)">上一张</button><span class="subtle">{{ candidates.findIndex(c=>c.id===candidate!.id)+1 }} / {{ candidates.length }}</span><button :disabled="candidates[candidates.length-1]?.id===candidate.id" @click="move(1)">下一张</button></div></div></div>
 <div class="candidate-strip"><button v-for="(c,i) in candidates" :key="c.id" :title="c.id" :class="{selected:previewId===c.id}" @click="changePreview(c.id)"><img :src="cardImage(c)" :alt="'候选 '+(i+1)" loading="lazy"><small>候选{{ i+1 }} · {{ mediaStatus(c.status) }}{{ focus.selected_candidate_id===c.id?' · 已选定':'' }}</small></button></div></template><p v-else class="subtle">暂无候选图片。</p></section><section v-else class="candidate-review empty-preview">选择资产查看候选图片。</section></div>
 <details v-if="imageJobs.length" class="asset-jobs" @toggle="jobsOpen=($event.target as HTMLDetailsElement).open"><summary>当前项目图片任务（{{ imageJobs.length }}）</summary><div v-for="j in jobsOpen?imageJobs.slice(0,jobCount):[]" :key="j.id" class="job-row"><div><strong>{{ j.worker_disconnected?'失联待核对':mediaStatus(j.status) }}</strong><small>{{ (j.asset_ids||[j.asset_id]).filter(Boolean).join('、') }} · {{ j.id }}</small><small v-if="j.provider_mode==='fixture'">FIXTURE 模拟任务</small><small v-if="j.error" class="inline-error">{{ mediaError(j.error) }}</small><small v-if="j.warning" class="subtle">{{ mediaError(j.warning) }}</small><small v-if="j.provider_request_id">供应商任务 {{ j.provider_request_id }}</small><button v-if="j.status==='UNKNOWN'&&j.provider_request_id" class="ghost" :disabled="locked||activeJobs" @click="queryOriginal(j)">查询原任务（不重新生成）</button></div><details><summary>任务详情</summary><p>状态：{{ j.worker_disconnected?'失联待核对':mediaStatus(j.status) }}</p><p>任务编号：{{ j.id }}</p><p v-if="j.provider_request_id">服务请求编号：{{ j.provider_request_id }}</p><p v-if="j.error">失败原因：{{ mediaError(j.error) }}</p></details></div><MoreRows v-if="jobsOpen&&jobCount<imageJobs.length" :key="jobCount" @more="jobCount+=60" /></details>
 </section>
 <div v-if="large&&candidate&&focus" class="overlay image-lightbox" role="dialog" aria-modal="true" aria-label="候选图片大图" @click.self="large=false"><div class="image-lightbox-inner"><div class="panel-head"><strong>{{ assetName(focus) }} · {{ mediaStatus(candidate.status) }} · {{ candidate.width }} × {{ candidate.height }}</strong><button @click="large=false">关闭大图</button></div><div class="zoom-controls"><button @click="zoom=Math.max(1,zoom-0.25)">缩小</button><span>{{ Math.round(zoom*100) }}%</span><button @click="zoom=Math.min(4,zoom+0.25)">放大</button><button @click="zoom=1">适应窗口</button></div><div class="zoom-viewport"><div class="zoom-canvas" :style="{width:(zoom*100)+'%',height:(zoom*100)+'%'}"><img :src="candidate.url" :alt="assetName(focus)+'原始候选图'"></div></div><div class="actions"><button :disabled="candidates[0]?.id===candidate.id" @click="move(-1)">上一张</button><span>{{ candidates.findIndex(c=>c.id===candidate!.id)+1 }} / {{ candidates.length }}</span><button :disabled="candidates[candidates.length-1]?.id===candidate.id" @click="move(1)">下一张</button></div></div></div>
</template>
<style scoped>
.media-library{background:#fff;color:#263449}.fixture-banner{display:flex;gap:12px;flex-wrap:wrap;padding:10px 14px;border:1px solid #f2d786;background:#fff8df;border-radius:9px;color:#765b16;margin:12px 0}.media-notice{color:#276a4a}.gallery-header,.gallery-search,.media-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.gallery-header{justify-content:space-between;margin:16px 0}.gallery-search input{width:220px}.media-toolbar{margin:12px 0}.media-toolbar label{margin:0;display:flex;align-items:center;gap:8px}.media-toolbar select{width:auto;margin:0}.gallery-layout{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(320px,1fr);gap:16px;align-items:start}.gallery-layout>div:first-child{max-height:68vh;overflow-y:auto;overscroll-behavior:contain;padding-right:4px}.image-asset-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:10px}.image-asset{border:1px solid #e1e5eb;border-radius:10px;overflow:hidden;min-width:0;background:white}.image-asset.focused{border:2px solid #2293f5}.image-cover{padding:6px;border:0;border-radius:0;background:#f2f4f7;width:100%;aspect-ratio:1;display:grid;place-items:center;overflow:hidden;color:#697789}.image-cover img{width:100%;height:100%;object-fit:contain}.image-asset-info{padding:8px}.image-asset-info label{display:flex;gap:6px;align-items:center;margin:0}.image-asset-info input{width:auto;margin:0;flex:none}.asset-name{border:0;background:none;padding:0;text-align:left;min-width:0;color:#263449;font-size:13px;overflow-wrap:anywhere}.asset-name strong{display:block;line-height:1.5}.asset-code{display:block;margin-top:3px;font-size:12px;line-height:1.42;color:#586a80;overflow-wrap:anywhere}.image-asset-grid.list{grid-template-columns:1fr}.list .image-asset{display:flex;align-items:center}.list .image-cover{width:110px;aspect-ratio:16/9;flex:none}.candidate-review{background:#fff;border:1px solid #e4e8ed;border-radius:12px;padding:14px;min-width:0}.candidate-review h3{margin:0}.review-layout{display:flex;flex-direction:column;gap:12px}.review-preview{position:relative;padding:6px;background:#f4f6f8;border:1px solid #e4e8ed;width:100%}.review-preview img{width:100%;display:block;aspect-ratio:4/3;object-fit:contain}.review-preview small{position:absolute;right:10px;bottom:10px;background:#fff;padding:4px 8px;border-radius:4px;font-size:12px}.review-controls{overflow-wrap:anywhere;font-size:13px}.review-controls p{margin:7px 0}.review-controls>.chip{margin-left:6px}.candidate-strip{display:flex;gap:8px;overflow-x:auto;padding:12px 0}.candidate-strip button{flex:0 0 100px;padding:4px;text-align:left}.candidate-strip button.selected{border-color:#2293f5;background:#edf7ff}.candidate-strip img{width:100%;aspect-ratio:16/9;object-fit:contain;background:#f3f5f7}.candidate-strip small{display:block;font-size:12px;margin:4px 0}.empty-preview{min-height:180px;display:grid;place-items:center;color:#778393}.image-lightbox{z-index:20}.image-lightbox-inner{width:min(1400px,96vw);max-height:96vh;overflow:auto;background:#fff;color:#263449;padding:18px;border:1px solid #dbe1e8;border-radius:12px}.image-lightbox-inner .panel-head{align-items:center}.zoom-controls{display:flex;align-items:center;justify-content:center;gap:8px;margin:8px}.zoom-viewport{width:100%;height:65vh;overflow:auto;background:#f1f3f6;text-align:center}.zoom-canvas img{display:block;width:100%;height:100%;object-fit:contain}.gallery-search button.selected{border-color:#2293f5;color:#1674c8;background:#edf7ff}@media(max-width:900px){.gallery-layout>div:first-child{max-height:none;overflow:visible;padding-right:0}.gallery-layout{grid-template-columns:1fr}.image-asset-grid{grid-template-columns:repeat(auto-fill,minmax(140px,1fr))}}
</style>

