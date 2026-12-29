import type {TextExecution} from './workbench-api';

export function textExecutionLabel(info:TextExecution):string {
 if(!info.worker_available)return '任务后台离线';
 if(info.mode_confirmed===false)return '执行模式未确认';
 if(info.effective_mode==='fixture')return '模拟模式';
 if(info.effective_mode!=='real')return '执行模式未确认';
 return info.configured ? '生产模式' : '文本接口未配置';
}

export function mediaExecutionLabel(info:{effective_mode?:string;mode?:string}):string {
 const mode=info.effective_mode||info.mode;
 return mode==='real'?'生产模式':mode==='fixture'?'模拟模式':'执行模式未确认';
}
