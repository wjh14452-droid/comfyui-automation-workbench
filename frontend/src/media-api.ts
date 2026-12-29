export type MediaMode='fixture'|'real';
export type MediaObject=Record<string,any>;
export interface MediaSettings {mode:MediaMode;config_public?:MediaObject;[key:string]:any}
// Older manual imports have only the full-size image. Keep its URL for inspection.
export function cardImage(item:{url?:string;thumbnail_url?:string}){
  if(item.thumbnail_url)return item.thumbnail_url;
  const url=item.url||'';
  return url.startsWith('/api/workbench/media/files/')?url+(url.includes('?')?'&':'?')+'preview=1':url;
}
export interface MediaCandidate {id:string;asset_id?:string;status:'PENDING_REVIEW'|'APPROVED'|'REJECTED';url:string;thumbnail_url?:string;width?:number;height?:number;provider_mode?:MediaMode;source?:string;[key:string]:any}
export interface MediaAsset {asset_id:string;name?:string;type?:string;candidates:MediaCandidate[];selected_candidate_id?:string;[key:string]:any}
export interface MediaLibrary {project:MediaObject|null;assets:MediaAsset[];jobs:MediaObject[];provider_mode?:MediaMode;[key:string]:any}
export interface MediaPreflight {ready:boolean;missing:MediaObject[];segments:MediaObject[];[key:string]:any}
export interface MediaVideos {project?:MediaObject;jobs:MediaObject[];videos?:MediaObject[];selected?:Record<string,string>;recovered_candidates?:MediaObject[];[key:string]:any}
export interface MediaMutation {expected_version:number;request_id:string;compact_result?:boolean}
async function request<T>(path:string,options:RequestInit={}):Promise<T>{
 const response=await fetch('/api/workbench/media'+path,{...options,headers:{'Content-Type':'application/json',...(options.headers||{})}});
 let data:any;try{data=await response.json();}catch(e:any){if(e?.name==='AbortError')throw e;throw Error(`无法读取媒体服务响应（${response.status}）`);}
 if(!response.ok){const error:any=Error(data?.error?.message||`媒体请求未完成（${response.status}）`);error.code=data?.error?.code;error.details=data?.error?.details;error.status=response.status;throw error;}return data as T;
}
const projectPath=(id:string)=>'/projects/'+encodeURIComponent(id);
export interface AssetUsage {locked_relationships_current:boolean;locked_scenes:{episode_id:string;scene_id:string}[]}
export const getAssetUsage=(pid:string,aid:string,signal:AbortSignal)=>request<AssetUsage>(projectPath(pid)+'/assets/'+encodeURIComponent(aid)+'/usage',{signal});
const post=<T>(path:string,body:unknown)=>request<T>(path,{method:'POST',body:JSON.stringify(body)});
const promptPath=(pid:string,eid:string,sid:string)=>projectPath(pid)+'/videos/'+encodeURIComponent(eid)+'/segments/'+encodeURIComponent(sid)+'/prompt';
export const readVideoPrompt=(pid:string,eid:string,sid:string)=>request<MediaObject>(promptPath(pid,eid,sid));
export const readVideoSubmission=(pid:string,eid:string,sid:string,jid:string)=>request<MediaObject>(promptPath(pid,eid,sid).replace(/\/prompt$/,'/submission')+'?job_id='+encodeURIComponent(jid));
export const saveVideoPrompt=(pid:string,eid:string,sid:string,body:MediaObject)=>request<MediaObject>(promptPath(pid,eid,sid),{method:'PUT',body:JSON.stringify(body)});
export const getCharacterAudio=(pid:string,signal?:AbortSignal)=>request<MediaObject>(projectPath(pid)+'/audio',{signal});
export const saveCharacterAudio=(pid:string,speaker:string,body:MediaMutation&MediaObject)=>post<{project?:MediaObject;version?:number}>(projectPath(pid)+'/audio/'+encodeURIComponent(speaker),body);
export const getMediaSettings=(signal?:AbortSignal)=>request<MediaSettings>('/settings',{signal});
export const getMediaLibrary=(pid:string,signal?:AbortSignal,knownVersion?:number)=>request<MediaLibrary>(projectPath(pid)+'/library?compact=true'+(Number.isInteger(knownVersion)?'&known_version='+knownVersion:''),{signal});
export const generateImages=(pid:string,body:MediaMutation&{expected_provider_mode:MediaMode;asset_ids:string[];candidate_count:number})=>post<{project:MediaObject;jobs:MediaObject[]}>(projectPath(pid)+'/images',body);
export const reviewCandidate=(pid:string,aid:string,cid:string,body:MediaMutation&{action:'approve'|'reject'|'select';note?:string})=>post<{project:MediaObject}>(projectPath(pid)+'/assets/'+encodeURIComponent(aid)+'/candidates/'+encodeURIComponent(cid)+'/review',body);
export const approveLatestAssets=(pid:string,body:MediaMutation)=>post<{project:MediaObject;summary:{approved:string[];skipped:{asset_id:string;reason:string}[]}}>(projectPath(pid)+'/assets/approve-latest',body);
export const getMediaPreflight=(pid:string,eid:string,signal?:AbortSignal)=>request<MediaPreflight>(projectPath(pid)+'/preflight?episode_id='+encodeURIComponent(eid),{signal});
export const getMediaVideos=(pid:string,eid:string,signal?:AbortSignal)=>request<MediaVideos>(projectPath(pid)+'/videos?episode_id='+encodeURIComponent(eid)+'&compact=true',{signal});
export const getMediaVideoStatus=(pid:string,eid:string,signal?:AbortSignal)=>request<MediaObject>(projectPath(pid)+'/video-status?episode_id='+encodeURIComponent(eid),{signal});
export const generateVideos=(pid:string,body:MediaMutation&{expected_provider_mode:MediaMode;episode_id:string;segment_ids?:string[]})=>post<{project:MediaObject|null;version:number;jobs:MediaObject[]}>(projectPath(pid)+'/videos',body);
export const generateAllVideos=(pid:string,body:MediaMutation&{expected_provider_mode:MediaMode})=>post<{project:MediaObject;jobs:MediaObject[];skipped?:MediaObject[]}>(projectPath(pid)+'/videos/all',body);
export interface BulkVideoProgress {stage:'idle'|'preparing'|'enqueueing';episode:number;total:number;ready?:number}
export const getBulkVideoProgress=(pid:string,rid:string,signal:AbortSignal)=>request<BulkVideoProgress>(projectPath(pid)+'/videos/all/progress?request_id='+encodeURIComponent(rid),{signal});
export const approveAllVideosApi=(pid:string,body:MediaMutation)=>post<{project:MediaObject|null;version:number;summary:{approved:string[];already_approved?:string[];skipped:{episode_id:string;segment_id:string;reason:string}[]}}>(projectPath(pid)+'/videos/approve-all',body);
export const approveVideoApi=(pid:string,jobId:string,body:MediaMutation)=>post<MediaObject>(projectPath(pid)+'/videos/'+encodeURIComponent(jobId)+'/approve',body);
export const exportApprovedEpisodes=(pid:string,body:MediaMutation&{expected_provider_mode:MediaMode})=>post<{project:MediaObject|null;version:number;jobs:MediaObject[];ready_job_ids?:string[];skipped?:MediaObject[]}>(projectPath(pid)+'/exports/approved',body);
export function mediaStatus(status:string){return ({PENDING_REVIEW:'待人工审核',APPROVED:'已批准',REJECTED:'已拒绝',QUEUED:'排队中',RUNNING:'生成中',SUCCEEDED:'已完成',FAILED:'失败',UNKNOWN:'状态未知',NEEDS_USER_ACTION:'需要处理',CANCELLED:'已取消'} as Record<string,string>)[status]||status||'待处理';}
export function mediaError(value:any){return typeof value==='string'?value:value?.message||JSON.stringify(value||'');}
export const exportEpisodeVideo=(pid:string,body:MediaMutation&{expected_provider_mode:MediaMode;episode_id:string})=>post<{project:MediaObject;jobs?:MediaObject[];job?:MediaObject}>(projectPath(pid)+'/exports',body);
export const pollOriginalMediaJob=(pid:string,jobId:string,body:MediaMutation&{expected_provider_mode:MediaMode})=>post<{project:MediaObject;jobs?:MediaObject[];job?:MediaObject}>(projectPath(pid)+'/jobs/'+encodeURIComponent(jobId)+'/poll',body);

export const uploadImageCandidate=(pid:string,aid:string,body:MediaMutation&{filename:string;data_base64:string;expected_provider_mode:MediaMode})=>post<{project:MediaObject|null;version:number;candidate:MediaCandidate;replayed:boolean}>(projectPath(pid)+'/assets/'+encodeURIComponent(aid)+'/candidates/upload',body);
export const importImageBatch=(pid:string,body:MediaMutation&{expected_provider_mode:MediaMode;images:{asset_id:string;filename:string;client_id:string;data_base64:string}[]})=>post<{version:number;candidates?:MediaCandidate[];imported:{asset_id:string;candidate_id:string;filename:string;client_id:string}[];failed:{asset_id:string;filename:string;client_id:string;reason:string}[];replayed:boolean}>(projectPath(pid)+'/assets/import-images',body);
export const assetManifestDownload=(pid:string)=>'/api/workbench/media'+projectPath(pid)+'/assets/manifest';
export const prepareExportPackage=(pid:string,rid:string,variant:import('./approved-export').ExportVariant='prefer_clean')=>post<import('./approved-export').ExportPackage>(projectPath(pid)+'/exports/approved/local',{request_id:rid,variant});
export const episodeDownload=(pid:string,jid:string,variant:import('./approved-export').ExportVariant)=>'/api/workbench/media'+projectPath(pid)+'/exports/episode/'+encodeURIComponent(jid)+'/download?variant='+variant;
export const latestExportPackage=(pid:string,signal?:AbortSignal)=>request<{export:import('./approved-export').ExportPackage|null}>(projectPath(pid)+'/exports/approved/local',{signal});
export const readExportPackage=(pid:string,id:string,signal?:AbortSignal)=>request<import('./approved-export').ExportPackage>(projectPath(pid)+'/exports/approved/local/'+encodeURIComponent(id),{signal});
export const openExportFolder=(pid:string,id:string)=>post<{opened:boolean;directory:string}>(projectPath(pid)+'/exports/approved/local/'+encodeURIComponent(id)+'/open',{});
export const getExportSettings=(pid:string,signal?:AbortSignal)=>request<{directory:string;revision:number}>(projectPath(pid)+'/exports/settings',{signal});
export const saveExportSettings=(pid:string,directory:string,expected_revision:number)=>request<{directory:string;revision:number}>(projectPath(pid)+'/exports/settings',{method:'PUT',body:JSON.stringify({directory,expected_revision})});
