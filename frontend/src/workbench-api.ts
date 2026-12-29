import type { DraftProgress } from './draft-progress';
export type ErrorEnvelope={error?:{code?:string;message?:string;details?:unknown}};
export interface CatalogCandidateReview {
  root_count:number;
  valid_indices:number[];
  invalid:{index:number;error:string}[];
  conflicts:{asset_id:string;name:string;variants:{index:number;present:boolean;changes:Record<string,unknown>}[]}[];
  input_current?:boolean;
}
export interface Job {catalog_candidate_review?:CatalogCandidateReview;request_id?:string|null;unresolved_validation?:Array<{code:string;message:string;severity:string;episode_id?:string;scene_id?:string;person_ref?:string;source_batch_job_id?:string;batch_scope_label?:string}>;id:string;project_id:string;kind:string;status:string;stage?:string;episode_id?:string;asset_ids?:string[];dispatch_count?:number;physical_dispatch_count?:number;fixture_dispatch_count?:number;usage?:unknown;error?:unknown;created_at?:number;finished_at?:number;raw_available?:boolean;published?:boolean;reassemblable?:boolean;source_job_id?:string;auto_repair_of_job_id?:string;expansion_coverage?:{warnings?:{code:string;segment_id?:string;field?:string;reason?:string}[];requested_segment_ids:string[];applied_segment_ids:string[];missing_segment_ids:string[];stale_segment_ids:string[];complete:boolean};worker_disconnected?:boolean;upstream_cancel_supported?:boolean;handling?:{category:string;message:string;can_edit_storyboard:boolean;can_recover_storyboard:boolean;input_current:boolean;automatic_retry:boolean;next_step:string}}
export interface Queue {worker_available?:boolean;disconnected?:number;paused?:boolean;scope_paused?:boolean;effective_paused?:boolean;global_paused?:boolean;available?:boolean;scope?:string;project_id?:string|null;revision?:number}
export interface JobPage {items:Job[];page:number;page_size:number;total:number;pages:number;scope:string;project_id:string|null;stats:{total:number;queued:number;running:number;disconnected?:number;succeeded:number;failed:number;unknown:number;cancelled:number};queue:Queue}
export interface JobDetail {job:Job;raw?:unknown;technical?:unknown;artifacts?:unknown;evidence?:unknown}
export interface Profile {name:string;base_url:string;model:string;config_revision?:unknown;api_key_configured:boolean;api_key_masked?:string}
export interface Settings {revision:number;profile:Profile}
export interface Skill {id:string;stage:string;name:string;sha256:string;size_bytes:number;created_at:number;enabled:boolean;builtin:boolean}
export interface Skills {revision:number;items:Skill[]}
export interface WorkbenchBootstrap {version:string;build_id?:string;release?:string;workspace_id:string;revision:number;profile:{configured:boolean;model:string;offline_fake:boolean};capabilities:Record<string,boolean>;worker:{available:boolean;build_id?:string;owner_id?:string;heartbeat_at?:number};queue:{paused:boolean;queued:number;running:number};skills:Skill[]}
async function request<T>(path:string,options:RequestInit={}):Promise<T>{
 const response=await fetch('/api/workbench'+path,{...options,headers:{'Content-Type':'application/json',...(options.headers||{})}});
 let data:any;try{data=await response.json();}catch(e:any){if(e?.name==='AbortError')throw e;throw Error(`无法读取服务响应（${response.status}）`);}
 if(!response.ok){const error:any=Error(data?.error?.message||`请求未完成（${response.status}）`);error.code=data?.error?.code;error.details=data?.error?.details;error.status=response.status;throw error;}return data as T;
}
const post=<T>(path:string,body:unknown)=>request<T>(path,{method:'POST',body:JSON.stringify(body)});
export function getBootstrap(signal?:AbortSignal){return request<WorkbenchBootstrap>('/bootstrap',{signal});}
export function getJobs(params:{project_id?:string;page:number;page_size:number;status:string;kind:string;search:string},signal?:AbortSignal){const p=new URLSearchParams();for(const [k,v] of Object.entries(params))if(v!==undefined && v!=='')p.set(k,String(v));return request<JobPage>('/jobs?'+p.toString(),{signal});}
export function getJob(id:string,signal?:AbortSignal,summary=false){return request<JobDetail>('/jobs/'+encodeURIComponent(id)+(summary?'?summary=true':''),{signal});}
export function setQueue(paused:boolean,project_id?:string,expected_revision?:number){return post<{queue:Queue;message:string}>('/queue/'+(paused?'pause':'resume'),{...(project_id?{project_id}:{}),...(expected_revision!==undefined?{expected_revision}:{})});}
export function getQueue(project_id:string,signal?:AbortSignal){return request<{queue:Queue}>('/queue?project_id='+encodeURIComponent(project_id),{signal});}
export function cancelJob(id:string){return post<{job:Job;message:string}>('/jobs/'+encodeURIComponent(id)+'/cancel',{});}
export function getSettings(signal?:AbortSignal){return request<Settings>('/settings',{signal});}
export function saveSettings(expected_revision:number,profile:{name:string;base_url:string;model:string;api_key?:string}){return request<Settings>('/settings',{method:'PATCH',body:JSON.stringify({expected_revision,profile})});}
export function getSkills(signal?:AbortSignal){return request<Skills>('/skills',{signal});}
export function uploadSkill(expected_revision:number,stage:string,filename:string,content_base64:string){return post<{revision:number;item:Skill;items:Skill[]}>('/skills',{expected_revision,stage,filename,content_base64});}
export function activateSkill(id:string,expected_revision:number){return post<Skills>('/skills/'+encodeURIComponent(id)+'/activate',{expected_revision});}
export function readSkill(id:string,signal?:AbortSignal){return request<{item:Skill;content:string}>('/skills/'+encodeURIComponent(id)+'/content',{signal});}
export function readUpdateStatus(signal?:AbortSignal){return request<Record<string,unknown>>('/update/status',{signal});}
export function readVideos(projectId:string,signal?:AbortSignal){return request<Record<string,unknown>>('/videos?project_id='+encodeURIComponent(projectId),{signal});}
export function readCanvases(signal?:AbortSignal){return request<Record<string,unknown>>('/canvases',{signal});}

export interface TextCapacity {context_tokens?:number;input_tokens?:number;output_tokens?:number}
export interface TextInterface {id:string;name:string;base_url:string;model:string;config_revision:number;api_key_configured:boolean;api_key_masked?:string;max_concurrency?:number;capacity?:TextCapacity;status?:string;last_tested?:number|null;protocol_sample?:{checks?:Record<string,string>;[key:string]:unknown};capacity_source?:unknown}
export interface TextExecution {mode:'fixture'|'real';effective_mode:string;configured:boolean;active_id:string|null;worker_available:boolean;mode_confirmed?:boolean;message:string}
export interface TextInterfaces {revision:number;items:TextInterface[];active_id:string|null;execution:TextExecution}
export interface TextProfile {name:string;base_url:string;model:string;api_key?:string;max_concurrency?:number;capacity?:TextCapacity;capacity_origin?:Record<string,'manual'|'models_reported'>}
const ti='/text-interfaces';
export function testTextInterface(id:string,revision:number,requestId:string){return request<any>(ti+'/'+encodeURIComponent(id)+'/test',{method:'POST',body:JSON.stringify({expected_revision:revision,request_id:requestId,test_mode:'schema_stream',confirm_paid:true})});}
export function getTextInterfaces(signal?:AbortSignal){return request<TextInterfaces>(ti,{signal});}
export function saveTextInterface(id:string|null,expected_revision:number,profile:TextProfile){return request<TextInterfaces>(ti+(id?'/'+encodeURIComponent(id):''),{method:id?'PATCH':'POST',body:JSON.stringify({expected_revision,profile})});}
export function activateTextInterface(id:string,expected_revision:number){return post<unknown>(ti+'/'+encodeURIComponent(id)+'/activate',{expected_revision});}
export function deleteTextInterface(id:string,expected_revision:number){return request<unknown>(ti+'/'+encodeURIComponent(id),{method:'DELETE',body:JSON.stringify({expected_revision})});}
export function fetchTextModels(id:string,expected_revision:number){return post<{revision:number;items:{id:string;capacity?:TextCapacity}[];capacity?:TextCapacity;capacity_source?:unknown;message?:string}>(ti+'/'+encodeURIComponent(id)+'/models',{expected_revision});}
export function saveTextCapacity(id:string,expected_revision:number,capacity:TextCapacity){return post<unknown>(ti+'/'+encodeURIComponent(id)+'/capacity',{expected_revision,capacity});}

export function savedTextInterface(before:TextInterface[],after:TextInterface[],id:string|null):TextInterface|undefined {if(id)return after.find(item=>item.id===id);const prior=new Set(before.map(item=>item.id));const added=after.filter(item=>!prior.has(item.id));return added.length===1?added[0]:undefined;}

export function previewTextModels(profile:{profile_id?:string;base_url:string;api_key?:string},signal?:AbortSignal){return request<{items:{id:string;capacity?:TextCapacity}[];capacity?:TextCapacity;capacity_source?:unknown;message?:string}>(ti+'/models-preview',{method:'POST',body:JSON.stringify(profile),signal});}

export function getReleaseCatalog(signal?:AbortSignal){return request<any>('/release-catalog',{signal});}
export function saveReleaseCatalog(body:unknown){return post<any>('/release-catalog/releases',body);}
export function saveCustomerCatalog(body:unknown){return post<any>('/release-catalog/customers',body);}
export function recordCustomerReceipt(body:unknown){return post<any>('/release-catalog/receipts',body);}
export function getUpdateStatus(signal?:AbortSignal){return request<any>('/update/status',{signal});}
export function updateAction(action:'publisher'|'import'|'build'|'check'|'apply'|'rollback',body:unknown){return post<any>('/update/'+action,body);}
export interface ExpansionRetryOption {episode_id:string;missing_segment_ids:string[];used:number;limit:number}
export interface AutoFlowTextTotals {
  episodes:number;
  assets:number;
  scenes:number;
  asset_prompts:number;
  storyboards:number;
  video_prompts:number;
}
export interface AutoFlow {
 account_hold?:{category:'quota_exhausted'|'authentication_or_permission';job_id:string};
 dialogue_localization?:{target:string;total:number;completed:number;complete:boolean};
 run_policy?:string;
 project_version?:number;
 episode_count?:number;
 episode_progress?:{episodes:number;storyboards:number;prompt_episodes:number;segments:number;prompt_segments:number};
 automatic_recoveries?:Record<string,number>;
 strategy_switches?:Array<{stage:string;episode_id?:string;strategy:string;after:number}>;
 completed_scope?:'text';completed_draft_version?:string;text_totals?:AutoFlowTextTotals;expansion_budget_pause?:boolean;expansion_can_continue_others?:boolean;expansion_retry_options?:ExpansionRetryOption[];catalog_retry_action?:'split'|'resume';draft_progress?:DraftProgress;active_media?:Record<string,{queued:number;running:number}>;service_retry_deadlines?:Record<string,number>;auto_prompt_recoveries?:number;auto_expansion_repairs?:Record<string,number>;id:string;project_id:string;status:string;stage:string;plan_phase?:string;index:number;job_id:string|null;version:number;error:string|null;capacity_note?:string;queue_paused?:boolean;worker_available?:boolean;worker_held?:boolean;job_status?:string|null;job_stage?:string|null;job_error?:string|null;job_worker_disconnected?:boolean;episode_jobs?:{job_id:string;episode_id:string;kind?:string;status:string;stage?:string}[];unknown_retry_pending_jobs?:{job_id:string;episode_id:string}[]}
export function startAutoFlow(projectId:string,expected_version:number,catalog_two_batches=false){return post<AutoFlow>('/auto-flow/projects/'+encodeURIComponent(projectId)+'/start',{expected_version,catalog_two_batches});}
export function splitCatalogRestart(id:string,expected_version:number,retry_unknown_job_id:string){
 return post<AutoFlow>('/auto-flow/'+encodeURIComponent(id)+'/restart-plan-batched',{expected_version,catalog_two_batches:true,retry_unknown_job_id,accept_duplicate_charge:true});
}
export function getAutoFlow(id:string){return request<AutoFlow>('/auto-flow/'+encodeURIComponent(id));}

export function getCurrentAutoFlow(projectId:string,signal?:AbortSignal){return request<AutoFlow|null>('/auto-flow/projects/'+encodeURIComponent(projectId)+'/current',{signal});}

export function grantExpansionRetries(flowId:string,version:number,episode:ExpansionRetryOption,count:number){
 return post<AutoFlow>('/auto-flow/'+encodeURIComponent(flowId)+'/expansion-retries',{expected_version:version,episode_id:episode.episode_id,expected_limit:episode.limit,additional_attempts:count});
}
export function resumeAutoFlow(id:string,expected_version:number,retry_failed=false,retry_unknown_job_id?:string){return post<AutoFlow>('/auto-flow/'+encodeURIComponent(id)+'/resume',{expected_version,retry_failed,...(retry_unknown_job_id?{retry_unknown_job_id,accept_duplicate_charge:true}:{})});}
