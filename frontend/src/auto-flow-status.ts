import type {AutoFlow} from './workbench-api';

type CurrentDraft = {confirmed?:boolean; source_stale?:boolean; confirmed_version?:string|null};

export function autoFlowCompletion(flow:Pick<AutoFlow,'status'|'stage'|'completed_scope'|'completed_draft_version'|'error'>|null,
                                   draft?:CurrentDraft|null) {
 if(!flow)return null;
 const historical=!!draft && (draft.confirmed===false || !!draft.source_stale ||
   (!!flow.completed_draft_version && draft.confirmed_version!=null &&
    flow.completed_draft_version!==draft.confirmed_version));
 const textLabel=historical?'上次文本流程已完成':'文本已完成';
 if(flow.status==='COMPLETED'){
  if(flow.completed_scope==='text')return {kind:'text',label:textLabel,mediaPage:'资产库',historical} as const;
  if(flow.stage==='done')return {kind:'planning',label:'资产与场次规划已完成',mediaPage:'资产库'} as const;
  return {kind:'other',label:'已完成',mediaPage:'制作视频'} as const;
 }
 if(flow.status==='PAUSED' && ['images','video','export'].includes(flow.stage) && flow.error?.includes('手动')){
  return {kind:'legacy',label:textLabel,mediaPage:flow.stage==='images'?'资产库':'制作视频',historical} as const;
 }
 return null;
}

export function autoFlowPollDelay(flow:Pick<AutoFlow,'status'>|null) {
 return flow?.status==='ACTIVE' || flow?.status==='REVIEW' ? 3000 : null;
}

export function needsPromptCompletion(flow:AutoFlow|null):boolean {
 if(!flow || flow.status!=='PAUSED' || flow.stage!=='video_prompts')return false;
 const incomplete=(stage?:string|null)=>stage==='expansion_partial'||stage==='retained_historical';
 return incomplete(flow.job_stage) || Boolean(flow.episode_jobs?.some(job=>incomplete(job.stage)));
}
export function episodeJobStatus(status:string,stage?:string):string {
 if(stage==='expansion_complete_with_notes')return '已完成 · 有提示';
 if(stage==='expansion_partial')return '部分展开完成';
 if(stage==='retained_historical')return '结果已返回，未应用';
 return ({QUEUED:'排队中',RUNNING:'执行中',SUCCEEDED:'已完成',FAILED:'失败',UNKNOWN:'结果未决',NEEDS_USER_ACTION:'需要处理',CANCELLED:'已取消'} as Record<string,string>)[status]||status;
}
