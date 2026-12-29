import { ref } from 'vue';

export type Bridge={show:boolean;detected:boolean;cli_mode:boolean;cli:string};
export type EditSkill={id:string;name:string;content:string;sha256:string;builtin:boolean};
export type EditSettings=Bridge&{revision:number;agent_path:string;selected:string;skills:EditSkill[]};
export type EditSource={episode_id:string;source:string;label:string;path?:string;filename?:string;duration?:number;width?:number;height?:number;source_id?:string};
export type EditList={project_id:string;project_name:string;episodes:EditSource[];directory:string;skill:EditSkill};
export type Edited={episode_id:string;path:string;filename:string;duration:number;clips:number;unchanged:boolean;note:string};
export type EditJob={id:string;project_id:string;state:string;stage:string;message:string;directory:string;total:number;done:number;files:Edited[];issues:Record<string,string>;skill_name:string;episodes:string[]};
export const bridge=ref<Bridge|null>(null);
export async function editing<T>(path:string,body?:unknown,signal?:AbortSignal):Promise<T>{
 const res=await fetch('/api/workbench/auto-edit/'+path,{signal,cache:'no-store',...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
 const value=await res.json().catch(()=>null);
 if(!res.ok||!value)throw Error(value?.error?.message||'工作台暂时无法读取剪辑信息。');
 return value;
}
export async function refreshEditing(){
 try{bridge.value=await editing<Bridge>('agent')}catch{bridge.value=null}
}
export function publishEditingSettings(s:EditSettings){
 bridge.value={show:s.show,detected:s.detected,cli_mode:s.cli_mode,cli:s.cli};
}
export const editingPath=(id:string)=>'projects/'+encodeURIComponent(id)+'/';
export function editTime(seconds=0){
 const n=Math.round(seconds);
 return Math.floor(n/60)+':'+String(n%60).padStart(2,'0');
}
export function commandLine(args:string){
 const path=bridge.value?.cli||'r52-edit.cmd';
 return "& '"+path.replaceAll("'","''")+"' --port "+(location.port||'59024')+" "+args;
}
