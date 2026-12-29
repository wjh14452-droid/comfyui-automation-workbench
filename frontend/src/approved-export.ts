const submissionTickets=new Map<string,number>();
const receiptListeners=new Set<(pid:string,rid:string)=>void>();
export function beginApprovedExport(pid:string){const ticket=(submissionTickets.get(pid)||0)+1;submissionTickets.set(pid,ticket);return ticket;}
export function isLatestApprovedExport(pid:string,ticket:number){return submissionTickets.get(pid)===ticket;}
export function onApprovedExportReceipt(fn:(pid:string,rid:string)=>void){receiptListeners.add(fn);return ()=>receiptListeners.delete(fn);}
export function announceApprovedExportReceipt(pid:string,rid:string){for(const fn of receiptListeners)fn(pid,rid);}
export type ExportVariant='prefer_clean'|'original';
export const sourceLabels={
 clean:'去字幕副本',no_subtitles:'原片（未检出字幕）',original:'原片',
 unavailable:'原片（副本缺失或无法读取）',outdated:'原片（片源已变更）',unscanned:'原片（尚未检测）',
 pending:'原片（仍在处理）',failed:'原片（处理失败）',
};
export type ExportPackage={variant?:ExportVariant;id:string;project_id:string;request_id:string;state:string;stage:string;files_done:number;files_total:number;bytes_done:number;bytes_total:number;error?:string;directory:string;issues?:Record<string,string>;waiting_episodes?:string[];files:{source?:keyof typeof sourceLabels;episode_id:string;filename:string;path:string}[]};
export function exportSummary(row:ExportPackage){
 const count=row.files.length;
 if(row.state==='PARTIAL')return '已保存 '+count+'/'+row.files_total+' 集。'+(row.error||'未导出的集数请查看明细。');
 if(row.variant!=='prefer_clean')return `已导出 ${count} 集原片。`;
 const clean=row.files.filter(f=>f.source==='clean').length;
 const unchanged=row.files.filter(f=>f.source==='no_subtitles').length;
 const fallback=count-clean-unchanged;
 return `已导出 ${count} 集 · 去字幕 ${clean} 集 · 未检出字幕用原片 ${unchanged} 集`+
  (fallback?` · 另有 ${fallback} 集无可用副本，已用原片，请查看明细。`:'。');
}
export function createPackageTracker(options:{read:(pid:string,id:string,signal:AbortSignal)=>Promise<ExportPackage>;update:(row:ExportPackage,auto:boolean)=>void;failed:(message:string)=>void;schedule?:typeof setTimeout;cancel?:typeof clearTimeout}){
 let generation=0,controller:AbortController|undefined,timer:ReturnType<typeof setTimeout>|undefined;
 const schedule=options.schedule||setTimeout,cancel=options.cancel||clearTimeout;
 function stop(){generation++;controller?.abort();if(timer!==undefined)cancel(timer);timer=undefined;}
 function start(pid:string,id:string,auto=false){stop();const current=generation;
  const poll=async()=>{if(current!==generation)return;const c=new AbortController();controller=c;
   try{const row=await options.read(pid,id,c.signal);if(current!==generation||c.signal.aborted)return;options.update(row,auto);
    if(['QUEUED','RUNNING'].includes(row.state))timer=schedule(()=>{timer=undefined;void poll();},1500);
   }catch(e:any){if(current===generation&&!c.signal.aborted)options.failed(e.message||'导出状态读取失败');}
  };void poll();
 }
 return {start,stop};
}
