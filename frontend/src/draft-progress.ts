export interface DraftProgress {
 title?:string; phase:string; label:string; round:number;
 checked_lines:number; total_lines:number; pending_issues:number;
 changed_lines:number; unchanged_lines:number; repeated_issues:number;
 no_progress_reason?:string|null; complete:boolean;
}
export function belongsToDraftTask(job:{request_id?:string|null;kind:string},flowId:string){
 return !!flowId && !!job.request_id?.startsWith('auto:'+flowId+':') &&
 ['source_polish','arrange','dialogue_review','dialogue_repair','dialogue_translate'].includes(job.kind);
}
