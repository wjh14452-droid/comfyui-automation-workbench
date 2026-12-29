import {ref} from 'vue';
export interface Branding {name:string;logo:string|null;revision:number}
export const branding=ref<Branding>({name:'comfyui自动化工作台',logo:null,revision:0});
export const defaultLogo='/assets/workbench.svg';
let sequence=0;
async function request(options?:RequestInit):Promise<Branding>{
 const response=await fetch('/api/workbench/branding',options);
 const data=await response.json();
 if(!response.ok)throw Error(data?.error?.message||'外观设置暂不可用');
 return data;
}
export async function loadBranding(){const current=++sequence;const result=await request();if(current===sequence)branding.value=result;return result;}
export async function saveBranding(body:{name?:string;logo?:string|null;expected_revision:number;reset?:boolean}){
 const current=++sequence;const result=await request({method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(current===sequence)branding.value=result;return result;
}
